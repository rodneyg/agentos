// t1151u: Codex-free Google Docs append. Runs in the isolated agent-parallel profile (never Rodney's
// Chrome, no system clipboard: the paste is a synthetic ClipboardEvent inside the page).
// stdin: {"ops":[{"id","document_id","text"}]}  stdout: {"results":[{id, ok, detail}]}
import { withProfileTab } from '/Users/exampleowner/agent-queue/tools/bp_browser.mjs';

// t1169u: the marker was the first line cut to 80 chars, so docs_sync's '<head> (part 2)' chunk matched part 1
// and was skipped as 'already present' (a 714-char lesson addendum never reached the Lessons doc). Use the
// whole first line plus the start of the second line.
export function marker(text) {
  const lines = String(text || '').split('\n').map(s => s.trim()).filter(Boolean);
  return [lines[0] || '', (lines[1] || '').slice(0, 60)].filter(Boolean).join(' ').slice(0, 400);
}
const flat = s => String(s || '').replace(/[\u2018\u2019]/g, "'").replace(/[\u201c\u201d]/g, '"').replace(/\s+/g, ' ').trim();

async function exportText(page, id) {
  // context request shares the profile's cookies and follows the googleusercontent redirect (fetch() is CORS-blocked)
  const r = await page.context().request.get(`https://docs.google.com/document/d/${id}/export?format=txt`, { timeout: 30000 });
  return r.ok() ? await r.text() : `__HTTP_${r.status()}`;
}

async function appendOne(page, op) {
  const id = op.document_id;
  await page.goto(`https://docs.google.com/document/d/${id}/edit`, { waitUntil: 'domcontentloaded' });
  const ok = await page.waitForSelector('.kix-appview-editor', { timeout: 45000 }).then(() => true).catch(() => false);
  if (!ok) return { ok: false, detail: /accounts\.google/.test(page.url()) ? 'google sign-in required in agent profile' : 'doc editor did not load' };
  await page.waitForTimeout(2000);
  const before = await exportText(page, id);
  if (before.startsWith('__HTTP_')) return { ok: false, detail: `export ${before}` };
  const m = marker(op.text);
  if (m && flat(before).includes(flat(m))) return { ok: true, detail: 'already present (dedupe by first line)' };
  await page.click('.kix-appview-editor', { position: { x: 200, y: 200 } }).catch(() => {});
  await page.keyboard.press('Meta+ArrowDown'); await page.waitForTimeout(300);
  await page.keyboard.press('Enter'); await page.waitForTimeout(300);
  const el = await focusDoc(page);
  await pasteOverSelection(el, op.text, op.html);
  for (let i = 0; i < 20; i++) {
    await page.waitForTimeout(1500);
    const after = await exportText(page, id);
    if (m && flat(after).includes(flat(m))) return { ok: true, detail: `appended ${String(op.text).length} chars, read back matched` };
  }
  return { ok: false, detail: 'read-back did not show appended text' };
}

export function bodyCopyCount(after, text) {
  // How many times the new body appears in an exported Doc. The marker is the
  // title plus the start of the next line, so a Docs export title line alone
  // does not count as a copy.
  const m = flat(marker(text));
  if (!m) return 0;
  const got = flat(after);
  let n = 0, i = 0;
  while ((i = got.indexOf(m, i)) !== -1) { n += 1; i += m.length; }
  return n;
}

export function replaceSucceededRich(after, text) {
  // Rich (html) paste: list glyphs and table tabs differ from the plain text, so verify by a single copy of the
  // marker and a body length close to the plain text length.
  if (!after || String(after).startsWith('__HTTP_')) return false;
  if (bodyCopyCount(after, text) !== 1) return false;
  const want = flat(text).length, got = flat(after).length;
  return got >= want * 0.8 && got <= want * 1.3 + 500;
}

export function replaceSucceeded(before, after, text, rich) {
  if (rich) return replaceSucceededRich(after, text);
  // True only when the export is a single copy of the new body, not an append
  // on top of the previous body.
  if (!after || String(after).startsWith('__HTTP_')) return false;
  if (bodyCopyCount(after, text) !== 1) return false;
  const want = flat(text);
  const got = flat(after);
  if (want.length >= 40 && !got.includes(want.slice(0, Math.min(400, want.length)))) return false;
  const slack = Math.max(500, Math.floor(want.length * 0.3));
  if (want && got.length > want.length + slack) return false;
  return true;
}

async function focusDoc(page) {
  const frame = page.frameLocator('iframe.docs-texteventtarget-iframe');
  const el = frame.locator('[contenteditable="true"]');
  await page.click('.kix-appview-editor', { position: { x: 200, y: 80 } }).catch(() => {});
  await el.click({ timeout: 8000 }).catch(() => {});
  await el.evaluate((node) => node.focus()).catch(() => {});
  return el;
}

async function pasteOverSelection(el, text, html) {
  // COS-168: optional html flavor so headings, bullets and links keep their formatting (onboarding_sync).
  await el.evaluate((node, [value, rich]) => {
    node.focus();
    const dt = new DataTransfer(); dt.setData('text/plain', value);
    if (rich) dt.setData('text/html', rich);
    node.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
  }, [String(text), html ? String(html) : '']);
}

async function undoWrites(page, el, times) {
  await el.evaluate((node) => node.focus()).catch(() => {});
  for (let i = 0; i < times; i++) {
    await page.keyboard.press('Meta+Z');
    await page.waitForTimeout(400);
  }
}

async function replaceOne(page, op) {
  // Replace the body in place. Never trash or delete the Doc itself.
  // Select-all then paste over the selection (do not Backspace first: that can
  // drop the selection so the paste appends). If a pass still appends, undo it
  // so a failed update never leaves a stacked copy.
  const id = op.document_id;
  await page.goto(`https://docs.google.com/document/d/${id}/edit`, { waitUntil: 'domcontentloaded' });
  const ok = await page.waitForSelector('.kix-appview-editor', { timeout: 45000 }).then(() => true).catch(() => false);
  if (!ok) return { ok: false, detail: /accounts\.google/.test(page.url()) ? 'google sign-in required in agent profile' : 'doc editor did not load' };
  await page.waitForTimeout(2000);
  const before = await exportText(page, id);
  if (before.startsWith('__HTTP_')) return { ok: false, detail: `export ${before}` };
  const el = await focusDoc(page);
  for (let attempt = 1; attempt <= 3; attempt++) {
    await focusDoc(page);
    await page.keyboard.press('Meta+A');
    await page.waitForTimeout(400);
    await page.keyboard.press('Meta+A');
    await page.waitForTimeout(250);
    await pasteOverSelection(el, op.text, op.html);
    let last = '';
    for (let i = 0; i < 16; i++) {
      await page.waitForTimeout(1500);
      last = await exportText(page, id);
      if (last.startsWith('__HTTP_')) continue;
      if (replaceSucceeded(before, last, op.text, op.html)) {
        return { ok: true, detail: `replaced ${String(op.text).length} chars, read back matched, copies=1, attempt=${attempt}` };
      }
    }
    // The paste did not replace. Undo this attempt so we do not stack copies.
    await undoWrites(page, el, 3);
    await page.waitForTimeout(800);
    const rolled = await exportText(page, id);
    if (!rolled.startsWith('__HTTP_') && replaceSucceeded(before, rolled, op.text, op.html)) {
      return { ok: true, detail: `replaced ${String(op.text).length} chars after undo, read back matched, copies=1, attempt=${attempt}` };
    }
  }
  return { ok: false, detail: 'read-back did not show a single replaced body (update was undone to avoid stacked copies)' };
}

export async function runOps(ops) {
  const results = [];
  for (const op of ops) {
    try {
      const write = op.replace ? replaceOne : appendOne;
      const r = await withProfileTab('docs.google.com', async ({ page }) => { await page.setViewportSize({ width: 1400, height: 1000 }); return await write(page, op); }, { timeoutMs: op.replace ? 180000 : 45000, lockWaitMs: 300000 });
      results.push({ id: op.id, ...r, headers: [], read_back: [] });
    } catch (e) { results.push({ id: op.id, ok: false, detail: `docs-writer error ${String(e.message || e).slice(0, 100)}`, headers: [], read_back: [] }); }
  }
  return { results };
}

if (process.argv[1] && process.argv[1].endsWith('docs_code_writer.mjs') && !process.argv.includes('--lib')) {
  let input = ''; for await (const c of process.stdin) input += c;
  const { ops } = JSON.parse(input || '{"ops":[]}');
  const out = await runOps(ops).catch(e => ({ results: [], error: String(e.message || e) }));
  process.stdout.write(JSON.stringify(out) + '\n');
  process.exit(0);
}
