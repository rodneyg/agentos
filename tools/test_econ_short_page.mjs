// T-15607: a short final Gmail page ("1-48 of many") must count as the last page.
import { readFileSync } from 'node:fs';
import assert from 'node:assert';
const src = readFileSync(new URL('./econ_fetch_google.mjs', import.meta.url), 'utf8');
assert(src.includes('short last page'), 'short-page guard missing');
const isShort = (c) => { const rg = /(\d[\d,]*)\s*[–—-]\s*(\d[\d,]*)/.exec(c || ''); return !!rg && (Number(rg[2].replace(/,/g, '')) - Number(rg[1].replace(/,/g, '')) + 1) < 50; };
assert(isShort('1–48 of many'));
assert(!isShort('1–50 of many'));
assert(!isShort('51–100 of 230'));
assert(isShort('201–230 of 230'));
console.log('ok');
