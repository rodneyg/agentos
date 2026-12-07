import { gotoRange, norm } from '../../../tools/sheets_code_writer.mjs';
function fakePage(shown) {
  return { locator: () => ({ click: async () => {}, fill: async () => {}, press: async () => {}, inputValue: async () => shown }), waitForTimeout: async () => {} };
}
let fails = 0;
await gotoRange(fakePage('B7'), "'Tasks'!B7").catch(e => { fails++; console.error('unexpected', e.message); });
let threw = false; await gotoRange(fakePage('A1'), "'Tasks'!B7").catch(() => { threw = true; });
if (!threw) { fails++; console.error('mismatch did not throw'); }
if (norm('2026-11-23 06:02:29') !== norm('2026-11-23 6:02:29')) { fails++; console.error('date norm'); }
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
