// t1169u: a by-key row whose key differs from the value it writes into the key column must not
// append the key and the field into the same cell (the Jobs rise8/sentinellabs/shift5 URL rows).
import { keyFieldValue, findKeyRow } from '../../../tools/sheets_code_writer.mjs';
let fails = 0;
const fields = ['Applied date', 'Company', 'URL'];
const r = ['rise8 | Senior Software Engineer', '2026-11-23', 'rise8', 'https://job-boards.example/rise8/1'];
if (keyFieldValue(r, fields, 'URL') !== 'https://job-boards.example/rise8/1') { fails++; console.error('key field value not found'); }
if (keyFieldValue(['k', 'a', 'b', ''], fields, 'URL') !== null) { fails++; console.error('empty key field must be null'); }
if (keyFieldValue(r, ['Company'], 'URL') !== null) { fails++; console.error('absent key field must be null'); }
const grid = [['Company', 'URL'], ['x', 'https://job-boards.example/rise8/1'], ['y', 'rise8 | Senior Software Engineer']];
if (findKeyRow(grid, 1, 'rise8 | Senior Software Engineer', 'https://job-boards.example/rise8/1') !== 3) { fails++; console.error('key label row must win'); }
if (findKeyRow(grid, 1, 'nope', 'https://job-boards.example/rise8/1') !== 2) { fails++; console.error('must fall back to key field value'); }
if (findKeyRow(grid, 1, 'nope', null) !== 0) { fails++; console.error('no match must be 0'); }
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
