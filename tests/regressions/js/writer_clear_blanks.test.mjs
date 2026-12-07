// Nov 24 2026: 'Email Replies!A2' (start cell only) pasted 40 rows incl. blanks without clearing; O2 kept old text.
import { needsClear, parseRange } from '../../../tools/sheets_code_writer.mjs';
import { readFileSync } from 'node:fs';
let fails = 0;
const p = parseRange('Email Replies!A2');
if (!needsClear(p, [['a', 'b'], ['', '']], true)) { fails++; console.error('blank rows on a start-cell range must clear first'); }
if (!needsClear(p, [['a', '']], true)) { fails++; console.error('a blank cell must clear first'); }
if (!needsClear(p, [['a', 'b', 'c'], ['a']], true)) { fails++; console.error('a short row must clear first'); }
if (needsClear(p, [['a', 'b']], true)) { fails++; console.error('full rows on a start cell need no clear'); }
if (needsClear(p, [['a', '']], false)) { fails++; console.error('clearExact=false must never clear'); }
if (!needsClear(parseRange('Log!A2:C3'), [['a', 'b', 'c']], true)) { fails++; console.error('explicit ranges still clear'); }
const src = readFileSync(new URL('../../../tools/sheets_code_writer.mjs', import.meta.url), 'utf8');
if (!src.includes('if (needsClear(p, values, clearExact)) { await gotoRange')) { fails++; console.error('writeOnly must use needsClear'); }
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
