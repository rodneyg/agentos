// usage: node li_thread.mjs "<Name>" <shot.png> [sendfile] [attachfile]
import { withProfileTab } from '/Users/exampleowner/agent-queue/tools/bp_browser.mjs';
import { readFileSync } from 'fs';
const [name, shot, sendfile, attach] = process.argv.slice(2);
const t0 = Date.now(); const lg = (...a) => console.log(`[${((Date.now()-t0)/1000).toFixed(0)}s]`, ...a);
async function readMsgs(page) {
  return await page.$$eval('li.msg-s-message-list__event', els => els.map(e => {
    const n = e.querySelector('.msg-s-message-group__name, .msg-s-message-group__profile-link');
    const t = e.querySelector('time, .msg-s-message-list__time-heading, .msg-s-message-group__timestamp');
    const b = e.querySelectorAll('.msg-s-event-listitem__body');
    return { name: n ? n.innerText.trim() : '', time: t ? t.innerText.trim() : '', body: [...b].map(x => x.innerText.trim()).join(' || ').slice(0, 600), files: e.querySelectorAll('.msg-s-event-listitem__attachment-item, .ui-attachment').length };
  }));
}
await withProfileTab('linkedin', async ({ page }) => {
  await page.goto('https://www.linkedin.com/messaging/', { waitUntil: 'domcontentloaded', timeout: 60000 });
  await page.waitForSelector('li.msg-conversation-listitem', { timeout: 45000 });
  lg('list loaded');
  let item = page.locator('li.msg-conversation-listitem', { hasText: name }).first();
  if (!(await item.count())) {
    const box = page.locator('input#search-conversations, input[placeholder*="Search messages"]').first();
    await box.fill(name); await box.press('Enter'); await page.waitForTimeout(5000);
    item = page.locator('li.msg-conversation-listitem', { hasText: name }).first();
  }
  if (!(await item.count())) { lg('NOT_FOUND', name); return; }
  await item.locator('a, .msg-conversation-listitem__link').first().click();
  await page.waitForTimeout(5000);
  const head = (await page.locator('.msg-entity-lockup__entity-title, h2.msg-overlay-bubble-header__title, .msg-thread__link-to-profile').first().innerText().catch(() => '')).trim();
  lg('THREAD', head, page.url());
  let msgs = await readMsgs(page);
  let lastName = '';
  for (const m of msgs) { if (m.name) lastName = m.name; m.sender = lastName; console.log(JSON.stringify(m)); }
  if (shot) await page.screenshot({ path: shot, timeout: 20000 }).catch(e => lg('shot fail', e.message));
  if (!sendfile) return;
  if (!head.toLowerCase().includes(name.toLowerCase().split(' ')[0])) { lg('ABORT header mismatch', head); return; }
  const text = readFileSync(sendfile, 'utf8').trim();
  // Dec 2 2026 (t1392u gate): every LinkedIn send passes the shared policy entry point first. Exit 0 allow,
  // 16 block, 17 hold; any other result (including a missing policy.py) fails closed and nothing is sent.
  {
    const { spawnSync } = await import('node:child_process');
    const path = await import('node:path'); const url = await import('node:url');
    const here = path.dirname(url.fileURLToPath(import.meta.url));
    const root = process.env.AQ_ROOT || path.resolve(here, '..');
    const args = [path.join(here, 'policy.py'), 'check', '--kind=linkedin_dm', '--queue=' + root, '--name=' + name,
      '--to=' + name, '--body=' + text, '--channel=linkedin', '--caller=li_thread'];
    if (msgs.length) args.push('--reply');
    if (process.env.AQ_TASK_DIR) args.push('--task-dir=' + process.env.AQ_TASK_DIR);
    const r = spawnSync(process.env.PYTHON || '/usr/bin/python3', args, { encoding: 'utf8', timeout: 30000 });
    if (r.status !== 0) { lg(r.status === 17 ? 'POLICY_HELD' : 'POLICY_BLOCKED', String(r.stdout || r.stderr || '').trim().split('\n').pop()); return; }
  }
  // Dec 5 2026 (Rodney, human voice rule): tools/voice_lint.py blocks name-comma and greeting-plus-name openers,
  // "it's Rodney" self-intros, doubled @handles, em dashes and stiff AI phrases. Exit 0 ok, 19 blocked. Any other
  // result (including a missing voice_lint.py) fails closed and nothing is sent.
  {
    const { spawnSync } = await import('node:child_process');
    const path = await import('node:path'); const url = await import('node:url');
    const here = path.dirname(url.fileURLToPath(import.meta.url));
    const r = spawnSync(process.env.PYTHON || '/usr/bin/python3', [path.join(here, 'voice_lint.py'), 'check', '--channel=linkedin',
      '--to-name=' + name, '--text-file=' + sendfile], { encoding: 'utf8', timeout: 15000 });
    if (r.status !== 0) { lg('VOICE_LINT_BLOCKED', String(r.stdout || r.stderr || 'voice_lint error').trim().split('\n')[0]); return; }
  }
  if (msgs.some(m => m.body.includes(text.slice(0, 60)))) { lg('ALREADY_IN_THREAD'); return; }
  if (attach) {
    const fis = page.locator('input[type=file]'); let fi = fis.first(); for (let i = 0; i < await fis.count(); i++) { const acc = (await fis.nth(i).getAttribute('accept')) || ''; if (!/^image/.test(acc)) { fi = fis.nth(i); break; } }
    await fi.setInputFiles(attach); await page.waitForTimeout(6000); lg('attached', attach);
  }
  const box = page.locator('div.msg-form__contenteditable[contenteditable=true]').first();
  await box.click(); await box.fill(text); await page.waitForTimeout(1000);
  await page.locator('button.msg-form__send-button, button.msg-form__send-btn').first().click();
  await page.waitForTimeout(6000);
  msgs = await readMsgs(page);
  const hit = msgs.filter(m => m.body.includes(text.slice(0, 60)));
  lg(hit.length ? 'SENT_VERIFIED' : 'SEND_NOT_VERIFIED', JSON.stringify(hit.slice(-1)));
  if (hit.length) {  // record in the shared policy ledger so an identical send from any path is refused
    const { spawnSync } = await import('node:child_process'); const path = await import('node:path'); const url = await import('node:url');
    const here = path.dirname(url.fileURLToPath(import.meta.url));
    spawnSync(process.env.PYTHON || '/usr/bin/python3', [path.join(here, 'policy.py'), 'record', '--kind=linkedin_dm',
      '--queue=' + (process.env.AQ_ROOT || path.resolve(here, '..')), '--to=' + name, '--body=' + text], { encoding: 'utf8', timeout: 15000 });
  }
  if (shot) await page.screenshot({ path: shot.replace('.png', '-after.png'), timeout: 20000 }).catch(() => {});
}, { timeoutMs: 45000 });
lg('done');
process.exit(0);
