// Helpers for the ChatGPT Delegation System Learnings relay (t1553u, Nov 26 2026).
// post.mjs used document.body.innerText, which includes the unsent composer draft, so a
// typed-but-not-sent message was recorded as already_posted. Thread checks must ignore the composer.
export function alreadyPosted(threadText, marker) {
  return Boolean(marker) && typeof threadText === "string" && threadText.includes(marker);
}

export function confirmedPosted(threadText, composerText, marker) {
  return alreadyPosted(threadText, marker) && !(composerText || "").includes(marker);
}

// Browser-side: clone the thread and drop the composer before reading text.
export const STRIP_COMPOSER_JS = `(() => {
  const root = (document.querySelector("main") || document.body).cloneNode(true);
  root.querySelectorAll("form, [contenteditable='true'], textarea, #prompt-textarea").forEach((el) => el.remove());
  return root.innerText || "";
})()`;
