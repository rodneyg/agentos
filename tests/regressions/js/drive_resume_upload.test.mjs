// Nov 24 2026: resume uploads must produce a Drive view link and a filesystem-safe Drive name, and batch uploads.
import { linkFor, safeName } from '../../../tools/drive_resume_upload.mjs';
import { readFileSync } from 'node:fs';
let fails = 0;
if (linkFor('abc123') !== 'https://drive.google.com/file/d/abc123/view?usp=drivesdk') { fails++; console.error('link'); }
if (safeName('a/b:c?.pdf') !== 'a-b-c-.pdf') { fails++; console.error('name', safeName('a/b:c?.pdf')); }
const src = readFileSync(new URL('../../../tools/drive_resume_upload.mjs', import.meta.url), 'utf8');
if (!src.includes('async function uploadMany') || !src.includes('chooser.setFiles(tmps)')) { fails++; console.error('uploads must be batched'); }
console.log(fails ? 'FAIL' : 'OK'); process.exit(fails ? 1 : 0);
