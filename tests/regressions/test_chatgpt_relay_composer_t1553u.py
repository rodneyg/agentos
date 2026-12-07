"""t1553u (Nov 26 2026): nightly ChatGPT relay must not treat a composer draft as posted.

post.mjs used document.body.innerText, which includes the unsent prompt box. A typed-but-not-sent
message was recorded as already_posted, and the retry refused to send. The canonical path is
tools/chatgpt_relay_post.mjs, which reads thread text with the composer removed.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from _rt import AQ, Base, run


HELPER = AQ / "tools" / "chatgpt_relay_text.mjs"
POST = AQ / "tools" / "chatgpt_relay_post.mjs"


def _eval(expr: str) -> str:
    src = f"import {{ alreadyPosted, confirmedPosted }} from '{HELPER.as_posix()}'; console.log(JSON.stringify({expr}))"
    r = subprocess.run(["node", "--input-type=module", "-e", src], capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        raise AssertionError(r.stderr or r.stdout)
    return r.stdout.strip()


class ChatgptRelayComposer(Base):
    def test_helper_and_canonical_script_exist(self):
        self.assertTrue(HELPER.is_file())
        self.assertTrue(POST.is_file())
        post = POST.read_text(encoding="utf-8")
        self.assertIn("STRIP_COMPOSER_JS", post)
        self.assertIn("alreadyPosted", post)
        self.assertIn("confirmedPosted", post)
        self.assertNotIn("page.locator('body').innerText()", post)
        self.assertIn("policy.py", post)
        self.assertIn("chatgpt_thread", post)

    def test_draft_in_composer_is_not_posted(self):
        thread = "Good night. The preflight has not passed yet."
        composer = "Overnight Mini readiness check (26 Nov 2026, 9:30 PM ET) Results from the live system"
        marker = "Overnight Mini readiness check (26 Nov 2026, 9:30 PM ET)"
        # This is the old bug: body text (thread + composer) contains the marker.
        body = thread + "\n" + composer
        self.assertIn(marker, body)
        self.assertEqual(_eval(f"alreadyPosted({json.dumps(thread)}, {json.dumps(marker)})"), "false")
        self.assertEqual(_eval(f"confirmedPosted({json.dumps(thread)}, {json.dumps(composer)}, {json.dumps(marker)})"), "false")

    def test_marker_in_thread_is_posted(self):
        marker = "Overnight Mini readiness check (26 Nov 2026, 9:30 PM ET)"
        thread = "You said:\n" + marker + "\nResults from the live system\nChatGPT said:\nThe next step is..."
        self.assertEqual(_eval(f"alreadyPosted({json.dumps(thread)}, {json.dumps(marker)})"), "true")
        self.assertEqual(_eval(f"confirmedPosted({json.dumps(thread)}, '', {json.dumps(marker)})"), "true")

    def test_unconfirmed_if_marker_still_only_in_composer(self):
        marker = "Overnight Mini readiness check (26 Nov 2026, 9:30 PM ET)"
        thread = "Good night."
        composer = marker + " still sitting in the box"
        self.assertEqual(_eval(f"confirmedPosted({json.dumps(thread)}, {json.dumps(composer)}, {json.dumps(marker)})"), "false")

    def test_strip_composer_js_removes_prompt_box(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn("cloneNode(true)", text)
        self.assertIn("contenteditable", text)
        self.assertIn("#prompt-textarea", text)


if __name__ == "__main__":
    run()
