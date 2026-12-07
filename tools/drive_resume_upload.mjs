// t1174 follow-up (Nov 24 2026): Jobs rows got Mini file paths in Resume because the task drain copied the
// local path. Uploads a resume to My Drive (the folder the older Jobs resume links live in) through the
// isolated agent-parallel headless profile (never Rodney's Chrome, no OS input, no clipboard), reusing an
// existing file with the same name. stdin {"files":[{"path","name"}]} stdout {"results":[{path,id,link,uploaded}]}
import { withProfileTab } from '/Users/exampleowner/agent-queue/tools/bp_browser.mjs';
import { copyFileSync, mkdirSync, rmSync, existsSync } from 'node:fs';
export const linkFor = id => `https://drive.google.com/file/d/${id}/view?usp=drivesdk`;
export function safeName(n) { return String(n || '').replace(/[\/\\:*?"<>|]/g, '-').replace(/\s+/g, ' ').trim().slice(0, 150); }
async function findByName(page, name, tries = 12) {
  await page.goto(`https://drive.google.com/drive/search?q=${encodeURIComponent(`title:"${name}"`)}`, { waitUntil: 'domcontentloaded' });
  for (let i = 0; i < tries; i++) {
    await page.waitForTimeout(1000);
    const id = await page.evaluate(n => { for (const el of document.querySelectorAll('[data-id]')) { const t = (el.innerText || el.getAttribute('aria-label') || ''); if (t.includes(n) && /^[A-Za-z0-9_-]{20,}$/.test(el.getAttribute('data-id'))) return el.getAttribute('data-id'); } return null; }, name);
    if (id) return id;
  }
  return null;
}
// One chooser for the whole batch: ~40 s per file one at a time made a 103-file backfill take 70 min.
async function uploadMany(page, items) {
  const tmpDir = '/Users/exampleowner/agent-queue/state/drive-upload-tmp';
  mkdirSync(tmpDir, { recursive: true });
  const tmps = items.map(f => { const t = `${tmpDir}/${f.name}`; copyFileSync(f.path, t); return t; });
  try {
    await page.goto('https://drive.google.com/drive/my-drive', { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(4000);
    await page.locator('button:has-text("New")').first().click({ timeout: 15000 });
    await page.waitForTimeout(1000);
    const [chooser] = await Promise.all([page.waitForEvent('filechooser', { timeout: 15000 }), page.locator('[role=menuitem]:has-text("File upload")').first().click()]);
    await chooser.setFiles(tmps);
    await page.waitForTimeout(6000 + 1500 * tmps.length);
  } finally { for (const t of tmps) rmSync(t, { force: true }); }
}
export async function runFiles(files) {
  const results = [];
  await withProfileTab('drive.google.com', async ({ page }) => {
    await page.setViewportSize({ width: 1400, height: 1000 });
    const named = files.map(f => ({ ...f, name: safeName(f.name) }));
    const todo = [];
    for (const f of named) {
      if (!existsSync(f.path)) { results.push({ path: f.path, ok: false, detail: 'missing local file' }); continue; }
      const id = await findByName(page, f.name, 3).catch(() => null);
      if (id) results.push({ path: f.path, ok: true, id, link: linkFor(id), uploaded: false, name: f.name }); else todo.push(f);
    }
    if (todo.length) {
      try { await uploadMany(page, todo); } catch (e) { for (const f of todo) results.push({ path: f.path, ok: false, detail: String(e.message || e).slice(0, 120) }); return; }
      for (const f of todo) {
        const id = await findByName(page, f.name, 15).catch(() => null);
        results.push(id ? { path: f.path, ok: true, id, link: linkFor(id), uploaded: true, name: f.name } : { path: f.path, ok: false, detail: 'uploaded but not found by name', uploaded: true });
      }
    }
  }, { timeoutMs: 45000, lockWaitMs: 60000 });
  return { results };
}
if (process.argv[1] && process.argv[1].endsWith('drive_resume_upload.mjs') && !process.argv.includes('--lib')) {
  let input = ''; for await (const c of process.stdin) input += c;
  const { files } = JSON.parse(input || '{"files":[]}');
  const out = await runFiles(files).catch(e => ({ results: [], error: String(e.message || e) }));
  process.stdout.write(JSON.stringify(out) + '\n'); process.exit(0);
}
