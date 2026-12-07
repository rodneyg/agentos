// Place Google Docs in a 'Results Reports' Drive folder via the signed-in
// agent-parallel profile (never Rodney's everyday Chrome). Prefer the Drive
// API when a Bearer token appears on the session; otherwise use in-page
// cookie-backed Drive calls (cookies never leave the page) and a UI fallback.
// Tokens and cookies are never printed. stdin JSON, stdout JSON.
import { withProfileTab } from '/Users/exampleowner/agent-queue/tools/bp_browser.mjs';

const FOLDER_MIME = 'application/vnd.google-apps.folder';

function clip(s, n = 220) {
  return String(s || '').replace(/\s+/g, ' ').trim().slice(0, n);
}

async function stealBearer(page, timeoutMs = 8000) {
  let token = '';
  const grab = (req) => {
    const a = req.headers()['authorization'] || req.headers()['Authorization'] || '';
    const m = /^Bearer\s+(\S+)/i.exec(a);
    if (m) token = m[1];
    try {
      const u = new URL(req.url());
      const q = u.searchParams.get('access_token') || u.searchParams.get('token');
      if (q && q.length > 20) token = q;
    } catch { /* ignore */ }
  };
  page.on('request', grab);
  const t0 = Date.now();
  while (!token && Date.now() - t0 < timeoutMs) await page.waitForTimeout(300);
  page.off('request', grab);
  return token;
}

async function driveApi(token, method, path, body) {
  const res = await fetch(`https://www.googleapis.com/drive/v3${path}`, {
    method,
    headers: { Authorization: `Bearer ${token}`, Accept: 'application/json', 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let json = {};
  try { json = JSON.parse(text); } catch { /* not json */ }
  if (!res.ok) {
    const msg = (json.error && json.error.message) || text || res.status;
    throw new Error(`drive ${method} ${path.split('?')[0]} ${res.status}: ${clip(msg, 180)}`);
  }
  return json;
}

// All cookie use stays inside the page. Nothing is returned except API JSON/status.
async function inPageApi(page, method, path, body) {
  return await page.evaluate(async ({ method, path, body }) => {
    const cookies = document.cookie.split(';').map((s) => s.trim());
    const sapisid = (cookies.find((c) => c.startsWith('SAPISID=')) ||
      cookies.find((c) => c.startsWith('__Secure-1PAPISID=')) ||
      cookies.find((c) => c.startsWith('__Secure-3PAPISID=')) || '').split('=').slice(1).join('=');
    const headers = { Accept: 'application/json', 'Content-Type': 'application/json' };
    if (sapisid) {
      const origin = 'https://drive.google.com';
      const ts = Math.floor(Date.now() / 1000);
      const buf = await crypto.subtle.digest('SHA-1', new TextEncoder().encode(`${ts} ${sapisid} ${origin}`));
      const hash = [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');
      headers.Authorization = `SAPISIDHASH ${ts}_${hash}`;
    }
    const res = await fetch(`https://www.googleapis.com/drive/v3${path}`, {
      method,
      headers,
      credentials: 'include',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await res.text();
    return { status: res.status, text: text.slice(0, 4000) };
  }, { method, path, body });
}

function parseJson(text, fallback = {}) {
  try { return JSON.parse(text); } catch { return fallback; }
}

function apiAdapter(kind, token, page) {
  if (kind === 'bearer') {
    return (method, path, body) => driveApi(token, method, path, body);
  }
  return async (method, path, body) => {
    const r = await inPageApi(page, method, path, body);
    const json = parseJson(r.text, {});
    if (r.status < 200 || r.status >= 300) {
      const msg = (json.error && json.error.message) || r.text || r.status;
      throw new Error(`drive ${method} ${path.split('?')[0]} ${r.status}: ${clip(msg, 180)}`);
    }
    return json;
  };
}

async function findFolder(api, name, knownId, allowCreate = true) {
  if (knownId) {
    try {
      const f = await api('GET', `/files/${encodeURIComponent(knownId)}?fields=id,name,mimeType,trashed&supportsAllDrives=true`);
      if (f && f.id && !f.trashed && f.mimeType === FOLDER_MIME) return { id: f.id, created: false };
    } catch { /* stale id */ }
  }
  const q = `name='${String(name).replace(/'/g, "\\'")}' and mimeType='${FOLDER_MIME}' and trashed=false`;
  const r = await api('GET', `/files?q=${encodeURIComponent(q)}&fields=files(id,name)&pageSize=10&spaces=drive`);
  const files = r.files || [];
  if (files.length) return { id: files[0].id, created: false };
  if (!allowCreate) throw new Error('Results Reports folder not found');
  const created = await api('POST', '/files?fields=id,name', { name, mimeType: FOLDER_MIME });
  if (!created.id) throw new Error('folder create returned no id');
  return { id: created.id, created: true };
}

async function moveInto(api, fileId, folderId) {
  let meta = await api('GET', `/files/${encodeURIComponent(fileId)}?fields=id,name,parents,trashed&supportsAllDrives=true`);
  if (meta.trashed) {
    await api('PATCH', `/files/${encodeURIComponent(fileId)}?fields=id,trashed,parents&supportsAllDrives=true`, { trashed: false });
    meta = await api('GET', `/files/${encodeURIComponent(fileId)}?fields=id,name,parents,trashed&supportsAllDrives=true`);
    if (meta.trashed) throw new Error(`file ${fileId} is in trash`);
  }
  const parents = meta.parents || [];
  if (parents.includes(folderId)) return { id: fileId, already: true, name: meta.name || '' };
  const remove = parents.filter((p) => p !== folderId);
  const qs = `addParents=${encodeURIComponent(folderId)}` +
    (remove.length ? `&removeParents=${encodeURIComponent(remove.join(','))}` : '') +
    '&fields=id,parents&supportsAllDrives=true';
  await api('PATCH', `/files/${encodeURIComponent(fileId)}?${qs}`, {});
  return { id: fileId, already: false, name: meta.name || '' };
}

async function findByName(page, name, extraQuery = '', tries = 10) {
  const q = extraQuery ? `${extraQuery} title:"${name}"` : `title:"${name}"`;
  await page.goto(`https://drive.google.com/drive/search?q=${encodeURIComponent(q)}`, { waitUntil: 'domcontentloaded', timeout: 60000 });
  for (let i = 0; i < tries; i++) {
    await page.waitForTimeout(800);
    const id = await page.evaluate((n) => {
      for (const el of document.querySelectorAll('[data-id]')) {
        const t = (el.innerText || el.getAttribute('aria-label') || '');
        const id = el.getAttribute('data-id') || '';
        if (t.includes(n) && /^[A-Za-z0-9_-]{20,}$/.test(id)) return id;
      }
      return null;
    }, name);
    if (id) return id;
  }
  return null;
}


async function findInFolderByTitle(api, folderId, title) {
  const safe = String(title).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
  const q = `name='${safe}' and '${folderId}' in parents and trashed=false`;
  const r = await api('GET', `/files?q=${encodeURIComponent(q)}&fields=files(id,name,mimeType)&pageSize=25&spaces=drive&supportsAllDrives=true`);
  const exact = (r.files || []).filter((f) => f.name === title);
  return exact.length ? exact[0].id : '';
}

async function uiFindInFolderByTitle(page, folderId, title) {
  const q = `title:"${title}"`;
  if (folderId) {
    await page.goto(`https://drive.google.com/drive/folders/${folderId}`, { waitUntil: 'domcontentloaded', timeout: 60000 });
    await page.waitForTimeout(800);
  }
  await page.goto(`https://drive.google.com/drive/search?q=${encodeURIComponent(q)}`, { waitUntil: 'domcontentloaded', timeout: 60000 });
  for (let i = 0; i < 8; i++) {
    await page.waitForTimeout(800);
    const id = await page.evaluate((n) => {
      for (const el of document.querySelectorAll('[data-id]')) {
        const t = (el.innerText || el.getAttribute('aria-label') || '').trim();
        const id = el.getAttribute('data-id') || '';
        const first = (t.split('\n')[0] || '').trim();
        if ((first === n || t === n) && /^[A-Za-z0-9_-]{20,}$/.test(id)) return id;
      }
      return null;
    }, title);
    if (id) return id;
  }
  return '';
}

async function uiCreateFolder(page, name) {
  await page.goto('https://drive.google.com/drive/my-drive', { waitUntil: 'domcontentloaded', timeout: 60000 });
  await page.waitForTimeout(2500);
  const newBtn = page.locator('button:has-text("New"), button[aria-label="New"], div[role="button"]:has-text("New")').first();
  await newBtn.click({ timeout: 15000 });
  await page.waitForTimeout(600);
  const folderItem = page.locator('[role="menuitem"]:has-text("New folder"), [role="menuitem"]:has-text("Folder")').first();
  await folderItem.click({ timeout: 15000 });
  await page.waitForTimeout(600);
  const input = page.locator('input[type="text"], input[aria-label*="folder" i], [role="dialog"] input').last();
  await input.fill(name, { timeout: 10000 });
  const createBtn = page.locator('[role="dialog"] button:has-text("Create"), [role="dialog"] button:has-text("OK")').first();
  if (await createBtn.count()) await createBtn.click({ timeout: 8000 });
  else await input.press('Enter');
  await page.waitForTimeout(2500);
  const urlId = (page.url().match(/\/folders\/([A-Za-z0-9_-]{20,})/) || [])[1];
  if (urlId) return urlId;
  return await findByName(page, name, 'type:folder', 12);
}

async function locateFileRow(page, fileId, title) {
  const queries = [];
  if (title) queries.push(`type:document title:"${title}"`);
  if (title) queries.push(`title:"${title}"`);
  queries.push(fileId);
  queries.push(`"${fileId}"`);
  for (const q of queries) {
    await page.goto(`https://drive.google.com/drive/search?q=${encodeURIComponent(q)}`, { waitUntil: 'domcontentloaded', timeout: 60000 });
    for (let i = 0; i < 8; i++) {
      await page.waitForTimeout(800);
      const found = await page.evaluate((id) => {
        const nodes = document.querySelectorAll('[data-id], a[href], [aria-label]');
        for (const el of nodes) {
          const did = el.getAttribute('data-id') || '';
          const href = el.getAttribute('href') || '';
          const label = el.getAttribute('aria-label') || el.innerText || '';
          if (did === id || href.includes(id) || label.includes(id)) return true;
        }
        return false;
      }, fileId);
      if (found) return;
    }
  }
  throw new Error(`file ${fileId} not visible in Drive search`);
}

async function uiMove(page, fileId, folderName, folderId, title) {
  await locateFileRow(page, fileId, title);
  let row = page.locator(`[data-id="${fileId}"]`).first();
  if (!(await row.count())) {
    row = page.locator(`a[href*="${fileId}"]`).first();
  }
  if (!(await row.count())) {
    throw new Error(`no clickable row for ${fileId}`);
  }
  // Prefer the Drive "Move to" shortcut (z) after a regular select; fall back to the context menu.
  await row.click({ timeout: 15000 });
  await page.waitForTimeout(200);
  await page.keyboard.press('z');
  await page.waitForTimeout(800);
  let dialog = page.locator('[role="dialog"]');
  if (!(await dialog.count())) {
    await row.click({ button: 'right', timeout: 15000 });
    await page.waitForTimeout(600);
    const picked = await page.evaluate(() => {
      const nodes = [...document.querySelectorAll('[role="menuitem"], [role="menuitemradio"], [role="option"]')];
      const labels = nodes.map((e) => (e.getAttribute('aria-label') || e.textContent || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
      const hit = nodes.find((e) => {
        const lab = (e.getAttribute('aria-label') || e.textContent || '').replace(/\s+/g, ' ').trim();
        if (/trash|delete|remove/i.test(lab)) return false;
        return /^(move|move to|move to folder|organize)$/i.test(lab);
      });
      if (hit) { hit.click(); return { clicked: (hit.getAttribute('aria-label') || hit.textContent || '').trim() }; }
      return { labels: labels.slice(0, 25) };
    });
    if (picked.clicked && /organize/i.test(picked.clicked)) {
      // t1819u (Dec 1 2026): Drive now nests Move under Organize. Clicking Organize only opens the
      // submenu, so the old code never picked Move and threw "move dialog did not open".
      await page.waitForTimeout(600);
      const subPicked = await page.evaluate(() => {
        const nodes = [...document.querySelectorAll('[role="menuitem"], [role="menuitemradio"], [role="option"]')];
        const hit = nodes.find((e) => {
          const lab = (e.getAttribute('aria-label') || e.textContent || '').replace(/\s+/g, ' ').trim();
          if (/trash|delete|remove|organize|shortcut/i.test(lab)) return false;
          return /^move( to( folder)?)?(\s|$)/i.test(lab);
        });
        if (hit) { hit.click(); return true; }
        return false;
      });
      if (!subPicked) {
        await page.keyboard.press('ArrowRight').catch(() => {});
        await page.waitForTimeout(300);
        const sub2 = page.locator('[role="menuitem"]:has-text("Move")').first();
        if (await sub2.count()) await sub2.click({ timeout: 5000 }).catch(() => {});
      }
    }
    if (!picked.clicked) {
      // One more try: nested Organize menu
      const organize = page.locator('[role="menuitem"]:text-is("Organize")').first();
      if (await organize.count()) {
        await organize.click({ timeout: 5000 }).catch(() => {});
        await page.waitForTimeout(300);
        const sub = page.locator('[role="menuitem"]:text-is("Move"), [role="menuitem"]:text-is("Move to"), [role="menuitem"]:text-is("Move to folder")').first();
        if (await sub.count()) await sub.click({ timeout: 5000 }).catch(() => {});
      }
    }
    await page.waitForTimeout(800);
    dialog = page.locator('[role="dialog"]');
    if (!(await dialog.count())) {
      throw new Error(`move dialog did not open (${JSON.stringify(picked).slice(0, 180)})`);
    }
  }
  const search = page.locator('[role="dialog"] input, input[aria-label*="Search" i], input[placeholder*="Search" i]').last();
  if (await search.count()) {
    await search.fill(folderName, { timeout: 8000 });
    await page.waitForTimeout(1000);
  }
  const target = folderId
    ? page.locator(`[role="dialog"] [data-id="${folderId}"]`).first()
    : page.locator(`[role="dialog"] :text-is("${folderName}")`).first();
  if (await target.count()) await target.click({ timeout: 8000 });
  const moveBtn = page.locator('[role="dialog"] button:has-text("Move"), [role="dialog"] button:has-text("Move here")').first();
  await moveBtn.click({ timeout: 10000 });
  await page.waitForTimeout(1500);
}

let input = '';
for await (const c of process.stdin) input += c;
const job = JSON.parse(input || '{}');
const folderName = String(job.folder_name || 'Results Reports');
const knownId = String(job.folder_id || '');
const moveIds = Array.isArray(job.move_ids) ? job.move_ids.map(String).filter(Boolean) : [];
const titles = (job.titles && typeof job.titles === 'object') ? job.titles : {};
const findTitle = String(job.find_title || '').trim();
const findOnly = Boolean(findTitle) && moveIds.length === 0;
const out = { ok: false, folder_id: '', folder_url: '', folder_created: false, moved: [], found_id: '', detail: '' };

try {
  await withProfileTab('drive.google.com', async ({ page }) => {
    await page.setViewportSize({ width: 1400, height: 1000 });
    await page.goto('https://drive.google.com/drive/my-drive', { waitUntil: 'domcontentloaded', timeout: 60000 });
    if (/accounts\.google/.test(page.url())) throw new Error('google sign-in required in agent profile');
    await page.waitForTimeout(2000);

    let api = null;
    const token = await stealBearer(page, 6000);
    if (token) api = apiAdapter('bearer', token, page);
    else {
      try {
        const probe = await inPageApi(page, 'GET', '/files?pageSize=1&fields=files(id)&spaces=drive');
        if (probe.status >= 200 && probe.status < 300) api = apiAdapter('inpage', null, page);
        else { /* probe failed; UI fallback */ }
      } catch (e) {
        out.detail = clip(e && e.message ? e.message : e, 180);
      }
    }

    if (api) {
      const folder = await findFolder(api, folderName, knownId, !findOnly);
      out.folder_id = folder.id;
      out.folder_created = !!folder.created;
      out.folder_url = `https://drive.google.com/drive/folders/${folder.id}`;
      if (findTitle) {
        out.found_id = await findInFolderByTitle(api, folder.id, findTitle) || '';
      }
      if (findOnly) {
        out.ok = true;
        out.detail = out.found_id ? `found ${out.found_id}` : 'not found';
      } else for (const id of moveIds) {
        try {
          const r = await moveInto(api, id, folder.id);
          out.moved.push({
            id, ok: true, already: !!r.already,
            url: `https://docs.google.com/document/d/${id}/edit`,
            detail: r.already ? 'already in folder' : 'moved',
          });
        } catch (e) {
          out.moved.push({ id, ok: false, url: `https://docs.google.com/document/d/${id}/edit`, detail: clip(e && e.message ? e.message : e) });
        }
      }
    } else {
      // UI fallback, still the signed-in profile, no second Doc created.
      let folderId = knownId;
      let created = false;
      if (folderId) {
        await page.goto(`https://drive.google.com/drive/folders/${folderId}`, { waitUntil: 'domcontentloaded', timeout: 60000 });
        await page.waitForTimeout(1500);
        if (/accounts\.google/.test(page.url()) || /404|not found/i.test(await page.title())) folderId = '';
      }
      if (!folderId) {
        folderId = await findByName(page, folderName, 'type:folder', 8);
      }
      if (!folderId && !findOnly) {
        folderId = await uiCreateFolder(page, folderName);
        created = true;
      }
      if (!folderId) throw new Error('could not find or create the Results Reports folder');
      out.folder_id = folderId;
      out.folder_created = created;
      out.folder_url = `https://drive.google.com/drive/folders/${folderId}`;
      if (findTitle) {
        out.found_id = await uiFindInFolderByTitle(page, folderId, findTitle) || '';
      }
      if (findOnly) {
        out.ok = true;
        out.detail = out.found_id ? `found ${out.found_id}` : 'not found';
      } else for (const id of moveIds) {
        try {
          await uiMove(page, id, folderName, folderId, titles[id] || job.title || "");
          out.moved.push({
            id, ok: true, already: false,
            url: `https://docs.google.com/document/d/${id}/edit`,
            detail: 'moved',
          });
        } catch (e) {
          out.moved.push({ id, ok: false, url: `https://docs.google.com/document/d/${id}/edit`, detail: clip(e && e.message ? e.message : e) });
        }
      }
    }
  }, { timeoutMs: 120000, lockWaitMs: 120000 });
  if (!findOnly) {
    const failed = out.moved.filter((m) => !m.ok);
    out.ok = !!out.folder_id && failed.length === 0;
    if (!out.detail) {
      out.detail = out.ok
        ? (out.folder_created ? 'created folder' : 'found folder') + (moveIds.length ? `; moved ${out.moved.length}` : '')
        : (failed[0] ? failed[0].detail : 'folder not resolved');
    } else if (out.ok) {
      out.detail = (out.folder_created ? 'created folder' : 'found folder') + (moveIds.length ? `; moved ${out.moved.length}` : '');
    }
  }
} catch (e) {
  out.detail = clip(e && e.message ? e.message : e, 300);
}
process.stdout.write(JSON.stringify(out) + '\n');
process.exit(out.ok ? 0 : 1);
