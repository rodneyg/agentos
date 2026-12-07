// t1169u: docs_sync part 2 chunks must not dedupe against part 1.
import { marker } from '../../../tools/docs_code_writer.mjs';
let fails = 0;
const head = '2026-11-24 09:08 ET: Codex allocation starved the night; IDLE was reported, never diagnosed (t1169u)';
const p1 = `${head}\n- What happened: Monday 7 PM to midnight ET about 250 Codex launches\n- more`;
const p2 = `${head} (part 2)\n- 09:16 ET same incident: verify_gate scored economic scouts EMPTY`;
const flat = s => s.replace(/\s+/g, ' ').trim();
const docWithP1 = flat(`intro\n${p1}\nother`);
if (docWithP1.includes(flat(marker(p2)))) { fails++; console.error('part 2 deduped against part 1'); }
if (!docWithP1.includes(flat(marker(p1)))) { fails++; console.error('part 1 must still dedupe'); }
if (marker('one line only') !== 'one line only') { fails++; console.error('single line marker'); }
if (marker('') !== '') { fails++; console.error('empty marker'); }
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
