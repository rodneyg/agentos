// Canonical ChatGPT relay post (t1553u, Nov 26 2026). Replaces post.mjs for nightly preflight.
// Reads message.txt from the task folder, posts once into the existing thread, waits for the reply.
// Never treats composer draft text as a posted message. Never starts a new conversation.
// Never uses everyday Chrome. Uses the agent-parallel profile via withProfileTab.
import { withProfileTab } from '/Users/exampleowner/agent-queue/tools/bp_browser.mjs';
import { alreadyPosted, confirmedPosted, STRIP_COMPOSER_JS } from '/Users/exampleowner/agent-queue/tools/chatgpt_relay_text.mjs';
import { readFileSync, writeFileSync, mkdirSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const DIR = process.env.TASK_DIR || dirname(fileURLToPath(import.meta.url));
const EV = join(DIR, "evidence");
mkdirSync(EV, { recursive: true });
const MESSAGE = readFileSync(join(DIR, "message.txt"), "utf8").replace(/\s+$/, "");
const MARKER = (existsSync(join(DIR, "MARKER")) ? readFileSync(join(DIR, "MARKER"), "utf8") : MESSAGE.split("\n")[0]).trim();
const THREAD_ID = (existsSync(join(DIR, "THREAD_ID")) ? readFileSync(join(DIR, "THREAD_ID"), "utf8") : "6afd0036-58f8-83ea-9398-d3043e49eb35").trim();
const THREAD_URL = `https://chatgpt.com/c/${THREAD_ID}`;
const TITLE_RE = /delegation\s+system\s+learnings/i;

const et = () => new Date().toLocaleString("en-US", { timeZone: "America/Detroit" }) + " ET";
const report = (o) => {
  writeFileSync(join(EV, "report.json"), JSON.stringify({ ...o, checked_at_et: et() }, null, 2) + "\n");
};
const threadText = (page) => page.evaluate(STRIP_COMPOSER_JS);
const composerText = (page) => page.locator("#prompt-textarea, div[role='textbox'][contenteditable='true']").first().innerText().catch(() => "");
const shot = (page, name) => page.screenshot({ path: join(EV, name), fullPage: false });


function policyCheck() {
  // tools/policy.py is the shared gate (t1392u). This is a post into Rodney's existing ChatGPT thread,
  // not a public post, so kind=chatgpt_thread. Exit 0 allow, 16 block, 17 hold; fail closed.
  const root = process.env.AQ_ROOT || '/Users/exampleowner/agent-queue';
  let py = join(root, 'tools', 'policy.py');
  const r = spawnSync(process.env.PYTHON || '/usr/bin/python3', [
    py, 'check', '--kind=chatgpt_thread', '--queue=' + root, '--body=' + MESSAGE,
    '--caller=chatgpt_relay_post', '--channel=Delegation System Learnings',
    '--task-dir=' + DIR, '--dedupe-key=' + MARKER, '--reply',
  ], { encoding: 'utf8' });
  if (r.status === 0) return { ok: true };
  let why = (r.stderr || r.stdout || '').trim().split('\n')[0];
  try { why = JSON.parse((r.stdout || '').trim().split('\n').pop()).reason || why; } catch {}
  const verdict = r.status === 17 ? 'held' : 'blocked';
  return { ok: false, verdict, why };
}

function policyRecord() {
  const root = process.env.AQ_ROOT || '/Users/exampleowner/agent-queue';
  spawnSync(process.env.PYTHON || '/usr/bin/python3', [
    join(root, 'tools', 'policy.py'), 'record', '--kind=chatgpt_thread', '--queue=' + root,
    '--caller=chatgpt_relay_post', '--dedupe-key=' + MARKER, '--task-dir=' + DIR,
  ], { encoding: 'utf8' });
}

if (existsSync(join(EV, "report.json"))) {
  try {
    const prev = JSON.parse(readFileSync(join(EV, "report.json"), "utf8"));
    if (prev.posted || prev.already_posted || prev.confirmed_in_thread) {
      console.log("already recorded, not sending again");
      process.exit(0);
    }
  } catch {}
}

const gate = policyCheck();
if (!gate.ok) {
  report({ posted: false, reason: "POLICY_" + String(gate.verdict || "blocked").toUpperCase(), detail: gate.why || "" });
  console.log("policy refused send:", gate.verdict, gate.why);
  process.exit(0);
}

await withProfileTab("chatgpt.com", async ({ page }) => {
  await page.goto(THREAD_URL, { waitUntil: "domcontentloaded", timeout: 45000 });
  await page.waitForTimeout(8000);
  const titleOk = TITLE_RE.test((await page.title()) + " " + (await page.locator("body").innerText().catch(() => "")));
  if (!titleOk) {
    await shot(page, "01-wrong-thread.png");
    report({ posted: false, reason: "THREAD_TITLE_MISMATCH", url: page.url() });
    return;
  }
  const existing = await threadText(page);
  if (alreadyPosted(existing, MARKER)) {
    await shot(page, "02-already.png");
    report({ posted: false, already_posted: true, thread_ok: true, url: THREAD_URL });
    writeFileSync(join(EV, "thread-excerpt.txt"), existing.slice(Math.max(0, existing.indexOf(MARKER) - 40), existing.indexOf(MARKER) + 500));
    return;
  }
  const composer = page.locator("#prompt-textarea, div[role='textbox'][contenteditable='true']").first();
  await composer.click();
  await page.keyboard.press("Meta+A");
  await page.keyboard.press("Backspace");
  await page.keyboard.insertText(MESSAGE);
  await page.waitForTimeout(1000);
  const send = page.locator('button[data-testid="send-button"], button#composer-submit-button, button[aria-label="Send prompt"], button[aria-label="Send"]').first();
  if (await send.count() && await send.isEnabled().catch(() => false)) await send.click();
  else await composer.press("Enter");
  let ok = false;
  for (let i = 0; i < 30 && !ok; i++) {
    await page.waitForTimeout(1000);
    ok = confirmedPosted(await threadText(page), await composerText(page), MARKER);
  }
  await shot(page, "03-after-send.png");
  if (!ok) {
    report({ posted: false, confirmed_in_thread: false, reason: "SEND_UNCONFIRMED", url: page.url() });
    return;
  }
  if (!page.url().includes(THREAD_ID)) {
    await shot(page, "03-wrong-thread.png");
    report({ posted: false, reason: "WRONG_THREAD_AFTER_SEND", url: page.url() });
    return;
  }
  let last = "", stable = 0;
  for (let i = 0; i < 100 && stable < 4; i++) {
    await page.waitForTimeout(5000);
    const t = await threadText(page);
    const after = t.slice(t.lastIndexOf(MARKER));
    const streaming = await page.locator('button[data-testid="stop-button"]').count();
    if (after === last && !streaming && after.length > MESSAGE.length + 200) stable++;
    else stable = 0;
    last = after;
  }
  writeFileSync(join(EV, "reply-full.txt"), last);
  const promptIdx = last.lastIndexOf("This is my final instruction for tonight");
  if (promptIdx >= 0) writeFileSync(join(EV, "final-prompt.txt"), last.slice(promptIdx).trim() + "\n");
  const replyStart = last.lastIndexOf("ChatGPT said:");
  writeFileSync(join(EV, "reply.txt"), (replyStart >= 0 ? last.slice(replyStart) : last).trim() + "\n");
  await shot(page, "07-reply.png");
  policyRecord();
  report({ posted: true, confirmed_in_thread: true, reply_captured: stable >= 4, url: page.url() });
}, { timeoutMs: 45000, lockWaitMs: 120000 });
