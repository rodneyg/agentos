// t1169u: Log!A1826 with a 1825-row grid; the Name box answered 'A1', and the single-range path had no fallback.
import { beyondGridPlan } from '../../../tools/sheets_code_writer.mjs';
import { readFileSync } from 'node:fs';
let fails = 0;
const big = Array.from({ length: 1825 }, (_, i) => [`r${i + 1}`, 'x']);
const a = beyondGridPlan('A1826', 'A1', big, 1, 2);
if (!a || a.start !== 1825 || a.carry.length !== 1 || a.carry[0][0] !== 'r1825') { fails++; console.error('must anchor at last grid row', JSON.stringify(a && { s: a.start, n: a.carry.length })); }
if (beyondGridPlan('A1826', 'A1', big.slice(0, 10), 1, 2) !== null) { fails++; console.error('far target must refuse, never carry the tab'); }
const b = beyondGridPlan('A1764', 'A1761', big.slice(0, 1761), 1, 2);
if (!b || b.start !== 1761 || b.carry.length !== 3) { fails++; console.error('normal beyond-grid plan changed'); }
const src = readFileSync(new URL('../../../tools/sheets_code_writer.mjs', import.meta.url), 'utf8');
const wb = src.slice(src.indexOf('async function writeBlock'), src.indexOf('async function writeBlock') + 900);
if (!wb.includes('await writeOnly(page, rangeStr, values, clearExact, id)')) { fails++; console.error('writeBlock must use the beyond-grid fallback'); }
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
