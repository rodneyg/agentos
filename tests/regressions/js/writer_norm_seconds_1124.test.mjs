// Nov 24 2026: minute-formatted date-time cells read back without seconds; norm must treat them as equal.
import { norm } from '../../../tools/sheets_code_writer.mjs';
let fails = 0;
const eq = (a, b) => { if (norm(a) !== norm(b)) { fails++; console.error('expected equal', a, b); } };
const ne = (a, b) => { if (norm(a) === norm(b)) { fails++; console.error('expected different', a, b); } };
eq('2026-11-24 21:00:13', '2026-11-24 21:00');
eq('2026-11-23 06:02:29', '2026-11-23 6:02');
eq('2026-11-24 21:00:13 ET', '2026-11-24 21:00 ET');
ne('2026-11-24 21:00:13', '2026-11-24 21:01');
ne('2026-11-24', '2026-11-25');
eq('true', 'TRUE');
ne('T-15000 done 21:00:13 extra', 'T-15000 done 21:00 extra');
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
