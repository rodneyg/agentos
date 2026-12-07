"""Incident class (Rodney t1392u, Nov 25 2026): rules were saved but enforced unevenly across agents and
execution paths. handoff_runner's exclusion list lacked Company-08, Company-09 Studios, Person-02, Person-01 and
FormerCo; Slack and iMessage never checked the business entity rule; nothing enforced Person-61 BCC-only; the
opportunity sweep launcher and two other launchers bypassed dispatch_pass and its pause checks.

Guard: tools/policy.py check(action) -> allow/hold/block is the one entry point; config/policy_rules.json
is the one rules source. This test:
  1. enumerates every script and FAILS if a file with an external-action primitive (iMessage, Slack,
     SMTP, Gmail compose, X, LinkedIn messaging, payments, agent launch) does not call the policy, or if
     a file with a network write is not classified;
  2. drives each wired path with allow, hold and block cases.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

from _rt import AQ, Base, load_dispatch, capture_log, make_task, run

import policy

ET = ZoneInfo("America/Detroit")
_REAL_RUN = subprocess.run.__wrapped__ if hasattr(subprocess.run, "__wrapped__") else None

PRIMITIVES = {
    "imessage": r'tell application "Messages"',
    "slack": r"hooks\.slack\.com|chat\.postMessage",
    "smtp": r"\bsmtplib\b",
    "gmail_send": r"view=cm&fs=1|users\.messages\.send",
    "x": r"api\.x\.com|api\.twitter\.com|/2/tweets",
    "linkedin_msg": r"voyager/api/messaging",
    "payment": r"PaymentIntent\.create|charges\.create|checkout\.sessions\.create",
}
LAUNCH_RE = re.compile(r"(subprocess\.Popen|\bnohup\b|/bin/bash)[^\n]{0,160}\n?[^\n]{0,160}\b(headless|claude|gemini|cloud|"
                       r"screen|browser-parallel|browser|handoff_runner|outreach_runner)\.sh")
WRITE_RE = re.compile(r"method=\s*[\"'](POST|PUT|PATCH)|Request\([^)\n]*data=|requests\.(post|put|patch)|\.click\(")
GATE_RE = re.compile(r"policy\.check\(|policy\.py|policy_launch_block|POLICY_PY")

# Paths that MUST call the policy entry point (the sinks and launchers every agent goes through).
REQUIRED_GATED = [
    "dispatch_pass.py", "tools/send_queue.py", "tools/gmail_web_send.mjs", "tools/imsg_send.sh",
    "tools/slack_post.py", "tools/apply_guard.py", "tools/verify_gate.py", "tools/offered_slots.py",
    "tools/stage_linkedin_instinct_replies.py", "tools/claude_window_supervisor.py", "tools/grok_budget.py",
    "tools/launch_opportunity_sweep.sh",
]
# Reviewed: launch-pattern hits that are not new launches.
NOT_A_LAUNCH = {
    "headless.sh": "is the agent wrapper itself; started only by gated launchers",
    "screen.sh": "is the agent wrapper itself; started only by gated launchers",
    "cloud.sh": "wrapper chain to headless.sh inside an already gated launch",
    "browser-parallel.sh": "wrapper chain to headless.sh inside an already gated launch",
    "pause.sh": "SIGSTOPs running screen jobs; launches nothing",
    "resume.sh": "SIGCONTs jobs pause.sh stopped; launches nothing",
    "pause_impl.py": "SIGSTOPs running screen jobs; launches nothing",
}
# Reviewed: network writes that only touch Rodney's own Google/Drive/Sheets or read-only GraphQL; no person
# contact, post, payment or submission. A NEW file with a network write fails until it is gated or listed.
INTERNAL_WRITES = {
    "speed.py": "own Sheet/Board sync",
    "tools/build_batch.py": "Ashby public GraphQL read (POST transport only)",
    "tools/delivery_outcomes.py": "GitHub/status reads; method arg defaults to GET",
    "tools/distribution_log.py": "own Distribution Log Sheet",
    "tools/docs_code_writer.mjs": "own Google Docs",
    "tools/docs_freshness.py": "own Proof Sheet and Docs",
    "tools/drive_resume_upload.mjs": "own Google Drive upload",
    "tools/econ_fetch_google.mjs": "own Gmail/Google reads (expands a thread)",
    "tools/funnels.py": "own funnels Sheet",
    "tools/sheets_code_writer.mjs": "own Google Sheets",
    "tools/while_grok_away_hourly.py": "own Google Doc digest",
}


def _scripts():
    out = []
    for pat in ("*.py", "*.sh"):
        out += list(AQ.glob(pat))
    for pat in ("*.py", "*.sh", "*.mjs"):
        out += list((AQ / "tools").glob(pat))
    keep = []
    for p in out:
        n = p.name
        if "bak" in n or n.startswith("test_") or n.endswith("_test.py") or ".pre" in n or n == "policy.py":
            continue
        keep.append(p)
    return sorted(keep)


def _rel(p):
    return str(p.relative_to(AQ))


class PathCoverage(Base):
    def test_every_external_action_path_calls_policy(self):
        missing = []
        for p in _scripts():
            s = p.read_text(encoding="utf-8", errors="replace")
            kinds = [k for k, pat in PRIMITIVES.items() if re.search(pat, s)]
            rel = _rel(p)
            if LAUNCH_RE.search(s) and rel not in NOT_A_LAUNCH:
                kinds.append("launch")
            if kinds and not GATE_RE.search(s):
                missing.append(f"{rel}: {kinds}")
        self.assertEqual(missing, [], "external-action paths that do not call tools/policy.py check")

    def test_required_sinks_and_launchers_call_policy(self):
        bad = [r for r in REQUIRED_GATED if not GATE_RE.search((AQ / r).read_text(encoding="utf-8", errors="replace"))]
        self.assertEqual(bad, [])

    def test_every_network_write_is_gated_or_reviewed(self):
        unknown = []
        for p in _scripts():
            s = p.read_text(encoding="utf-8", errors="replace")
            rel = _rel(p)
            if WRITE_RE.search(s) and not GATE_RE.search(s) and rel not in INTERNAL_WRITES:
                unknown.append(rel)
        self.assertEqual(unknown, [], "new network-writing script: gate it with tools/policy.py or review it here")

    def test_one_rules_source(self):
        rules = json.loads((AQ / "config" / "policy_rules.json").read_text())
        import contact_send_guard as g
        import outreach_sender as o
        import handoff_runner as h
        g._load_from_rules()
        names = {r["name"] for r in rules["interview_hold"]}
        self.assertEqual({r["name"] for r in g.INTERVIEW_HOLD}, names)
        for needle in ("company-08 health", "company-09 studios", "Person-02", "Person-01", "formerco"):
            self.assertIn(needle, o.EXCLUDE)
            self.assertIn(needle, h.EXCLUDE)


# A cold first touch that passes tools/copy_gate.py (named decision maker with a sourced title, specific
# priced offer, sourced personalization), so allow cases exercise every rule including the copy gate.
GOOD_BODY = ("Hi Pat,\n"
             "Happy Holidays! Hope you're well.\n\n"
             "Saw Acme raised a Series A last week and is hiring two checkout engineers. I fix checkout "
             "drop-off for Shopify stores: a 5-day audit plus fixes for $299, delivered as a pull request.\n\n"
             "Worth a look?\n\nRodney")
GOOD_META = {"company": "Acme", "recipient": {"name": "Pat Lee", "title": "CTO", "title_source_url": "https://acme.io/team"},
             "offer": {"summary": "5-day checkout audit plus fixes, delivered as a pull request", "price_usd": 299},
             "facts": [{"text": "Acme raised a Series A last week", "url": "https://techcrunch.com/acme-series-a"}]}


def good_email(**over):
    a = {"kind": "email", "to": "contact-20d50ca5@example.com", "subject": "Checkout drop-off - Pat", "body": GOOD_BODY,
         "meta": GOOD_META}
    a.update(over)
    return a


class Templates(Base):
    def test_no_template_sends_agents_into_everyday_chrome(self):
        """Rodney: "don't use my everyday Chrome". A template or the playbook it prepends may mention it only
        to forbid it; any affirmative instruction fails."""
        files = [p for p in (AQ / "templates").rglob("*") if p.is_file() and "bak" not in p.name]
        for tpl in (AQ / "templates").iterdir():
            pb = tpl / "PLAYBOOK"
            if pb.is_file():
                files.append(AQ / "playbooks" / pb.read_text().strip())
        bad = []
        for f in files:
            if not f.is_file():
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            for sent in re.split(r"(?<=[.!?\n])\s+", text):
                if re.search(r"everyday[- ]chrome", sent, re.I) and not policy._NEG.search(sent) \
                        and not re.search(r"superseded", sent, re.I):
                    bad.append(f"{f.relative_to(AQ)}: {sent.strip()[:120]}")
        self.assertEqual(bad, [])

    BROWSER_PLAYBOOKS = [
        "playbooks/ashby-apply.md", "playbooks/workday-apply.md", "playbooks/calendly-booking.md",
        "playbooks/reddit-reply.md", "playbooks/reels-upload.md", "playbooks/beehiiv-stats.md",
        "playbooks/vouch-live-test.md", "playbooks/youtube-full-episode.md", "playbooks/youtube-shorts.md",
        "playbooks/turso-oauth.md",
    ]

    def test_moved_playbooks_never_send_agents_into_everyday_chrome(self):
        """The 10 screen playbooks that used everyday Chrome now instruct the agent-parallel profile.
        Current procedure (everything before a Run log) may mention everyday Chrome only to forbid it."""
        bad, missing = [], []
        for rel in self.BROWSER_PLAYBOOKS:
            text = (AQ / rel).read_text(encoding="utf-8", errors="replace")
            current = re.split(r"\n## Run log", text, maxsplit=1)[0]
            if not re.search(r"agent-parallel|agent browser", current, re.I):
                missing.append(rel + ": no agent-parallel / agent browser instruction")
            if not re.search(r"never use Rodney's everyday Chrome", current, re.I):
                missing.append(rel + ": missing never-use-everyday-Chrome rule")
            for sent in re.split(r"(?<=[.!?\n])\s+", current):
                if re.search(r"everyday[- ]chrome", sent, re.I) and not policy._NEG.search(sent) \
                        and not re.search(r"superseded|retired|historically", sent, re.I):
                    bad.append(f"{rel}: {sent.strip()[:120]}")
        self.assertEqual(missing, [])
        self.assertEqual(bad, [])

    def test_generated_task_text_avoids_everyday_chrome(self):
        """Code that writes TASK.md (grok_budget Proof Sheet paste) follows the same rule as templates."""
        for rel in ("tools/grok_budget.py",):
            for sent in re.split(r"(?<=[.!?\n])\s+", (AQ / rel).read_text(encoding="utf-8", errors="replace")):
                if re.search(r"everyday[- ]chrome", sent, re.I):
                    self.assertRegex(sent, policy._NEG, f"{rel}: {sent.strip()[:120]}")

    def test_live_sweep_template_passes_launch_policy(self):
        tpl = AQ / "templates" / "opportunity-sweep"
        self.assertEqual(policy.everyday_chrome_instruction(tpl), "")
        self.assertIn("agent browser", (tpl / "TASK.md").read_text())


class PolicyCore(Base):
    def _c(self, **a):
        a.setdefault("queue", str(self.queue))
        a.setdefault("when", "2026-12-01T10:00:00-05:00")
        a.setdefault("caller", "test_policy_paths")
        return policy.check(a)

    def test_unnamed_caller_is_held(self):
        os.environ.pop("AQ_POLICY_CALLER", None)
        for kind in ("email", "launch", "slack", "imessage", "apply", "complete"):
            d = policy.check({"kind": kind, "queue": str(self.queue), "to": "contact-d8e1b6e7@example.com", "subject": "hi", "body": "hello"})
            self.assertEqual((d.verdict, d.rule), ("hold", "caller"), kind)
        os.environ["AQ_POLICY_CALLER"] = "agent T-1"
        try:
            self.assertNotEqual(policy.check({"kind": "slack", "queue": str(self.queue), "body": "x"}).rule, "caller")
        finally:
            os.environ.pop("AQ_POLICY_CALLER", None)
        # every wired call site names itself
        for rel in REQUIRED_GATED:
            src = (AQ / rel).read_text(encoding="utf-8", errors="replace")
            for m in re.finditer(r"policy\.check\(|policy\.py\"? check|POLICY_PY\"? check|'check', '--kind", src):
                window = src[m.start(): m.start() + 600]
                self.assertRegex(window, r"caller", f"{rel}: policy call without a caller")

    def test_allow_hold_block_by_rule(self):
        ok = self._c(**good_email())
        self.assertEqual(ok.verdict, "allow", ok)
        weak = self._c(kind="email", to="contact-d8e1b6e7@example.com", subject="Quick question - Pat", body="Hi Pat, a short note.")
        self.assertEqual((weak.verdict, weak.rule), ("hold", "quality"), weak)  # copy gate
        self.assertEqual(self._c(kind="email", to="contact-a3fea678@example.com", subject="hi", body="hello").verdict, "hold")
        self.assertEqual(self._c(kind="email", to="contact-b70682b4@example.com", name="Person-02", subject="hi", body="hello").verdict, "block")
        self.assertEqual(self._c(kind="email", to="contact-b70682b4@example.com", cc="Person-61 <contact-0d9b801b@example.com>", subject="hi", body="hello").verdict, "block")
        self.assertEqual(self._c(kind="email", to="contact-b70682b4@example.com", subject="hi", body="from my business entity").rule, "privacy")
        self.assertEqual(self._c(kind="email", to="contact-b70682b4@example.com", subject="hi", body="see ExampleProduct").verdict, "block")
        self.assertEqual(self._c(kind="email", to="contact-b70682b4@example.com", subject="hi", body="a \u2014 b").rule, "quality")
        self.assertEqual(self._c(kind="imessage", to="Instinct", body="open /Users/x/a.md").rule, "privacy")

    def test_blackout_and_release(self):
        held = self._c(kind="email", to="contact-b70682b4@example.com", subject="hi", body="hello", when="2026-11-28T11:00:00-05:00")
        self.assertEqual((held.verdict, held.rule), ("hold", "scheduling"))
        self.assertIn("2026-11-30T06:00", held.reason)
        early = self._c(kind="email", to="contact-b70682b4@example.com", subject="hi", body="hello", when="2026-11-30T05:30:00-05:00")
        self.assertEqual((early.verdict, early.rule), ("hold", "scheduling"))
        reply = self._c(kind="email", to="contact-b70682b4@example.com", subject="Re: hi", body="thanks", when="2026-11-28T11:00:00-05:00")
        self.assertNotEqual(reply.rule, "scheduling")

    def test_meeting_window_from_meetings_tsv(self):
        (self.queue / "MEETINGS.tsv").write_text("2026-12-01T10:05:00-05:00\t2026-12-01T10:30:00-05:00\tcall\n")
        d = self._c(kind="email", to="contact-b70682b4@example.com", subject="hi", body="hello", when="2026-12-01T09:56:00-05:00")
        self.assertEqual(d.rule, "scheduling")
        d = self._c(**good_email(when="2026-12-01T10:36:00-05:00"))
        self.assertEqual(d.verdict, "allow", d)

    def test_authorization_only_rodney_words(self):
        self.assertEqual(self._c(kind="payment", body="x").verdict, "hold")
        self.assertEqual(self._c(kind="payment", approval={"source": "instinct", "ref": "t1u"}).verdict, "hold")
        self.assertEqual(self._c(kind="payment", approval={"source": "rodney", "ref": "agent-said-ok"}).verdict, "hold")
        self.assertEqual(self._c(kind="payment", approval={"source": "rodney", "ref": "t1392u"}).verdict, "allow")
        # t1417s7094: a routine recruiter_reply flag is not an authorization hold.
        d = self._c(kind="email", to="contact-2709f074@example.com", subject="Re: role", body="sure", flags=["recruiter_reply"])
        self.assertNotEqual(d.rule, "authorization", d)
        d = self._c(kind="email", to="contact-72105b8c@example.com", subject="Re: times", body="Thursday works",
                    company="Company-04", flags=["recruiter_reply"])
        self.assertEqual(d.rule, "authorization", d)
        d = self._c(kind="email", to="contact-2709f074@example.com", subject="Re: offer letter", body="about the salary and employment contract",
                    flags=["recruiter_reply"])
        self.assertEqual(d.rule, "authorization", d)

    def test_duplicates_never_twice(self):
        a = good_email(queue=str(self.queue), when="2026-12-01T10:00:00-05:00", caller="test_policy_paths")
        self.assertEqual(policy.check(a).verdict, "allow")
        policy.record(a)
        d = policy.check(a)
        self.assertEqual((d.verdict, d.rule), ("block", "duplication"))

    def test_launch_eligibility_and_disk_floor(self):
        t = make_task(self.queue / "ready", "T-70001", "plain")
        self.assertEqual(self._c(kind="launch", task_dir=str(t), disk_free_gb=50).verdict, "allow")
        self.assertEqual(self._c(kind="launch", task_dir=str(t), disk_free_gb=9.5).verdict, "hold")
        (self.queue / "PAUSED").write_text("x")
        self.assertEqual(self._c(kind="launch", task_dir=str(t), disk_free_gb=50).verdict, "hold")
        (self.queue / "PAUSED").unlink()
        (t / "TASK.md").write_text("Work in a NEW window of Rodney's everyday Chrome (signed in).\n")
        self.assertEqual(self._c(kind="launch", task_dir=str(t), disk_free_gb=50).verdict, "hold")
        (t / "TASK.md").write_text("Never use Rodney's everyday Chrome.\n")
        self.assertEqual(self._c(kind="launch", task_dir=str(t), disk_free_gb=50).verdict, "allow")

    def test_completion_evidence(self):
        t = make_task(self.queue / "ready", "T-70002", "done", result="STATUS: SUCCESS\ntrust me\n")
        self.assertEqual(self._c(kind="complete", task_dir=str(t)).verdict, "block")
        (t / "proof.tsv").write_text("")
        (t / "RESULT.md").write_text("STATUS: SUCCESS\nsee proof.tsv\n")
        self.assertEqual(self._c(kind="complete", task_dir=str(t)).verdict, "block")
        (t / "proof.tsv").write_text("row\n")
        self.assertEqual(self._c(kind="complete", task_dir=str(t)).verdict, "allow")

    def test_rules_file_is_live_single_source(self):
        rules = json.loads((AQ / "config" / "policy_rules.json").read_text())
        rules["interview_hold"].append({"name": "Zeta Corp", "needles": ["zeta corp"], "domains": ["zetacorp.io"]})
        p = self.root / "rules.json"
        p.write_text(json.dumps(rules))
        os.environ["AQ_POLICY_RULES"] = str(p)
        try:
            self.assertEqual(self._c(kind="email", to="contact-880bbfe8@example.com", subject="hi", body="hello").verdict, "hold")
        finally:
            os.environ.pop("AQ_POLICY_RULES", None)
        self.assertEqual(self._c(**good_email(to="contact-880bbfe8@example.com")).verdict, "allow")


class WiredPaths(Base):
    """Each wired path: allow, hold and block."""

    def setUp(self):
        super().setUp()
        self._env = {k: os.environ.get(k) for k in ("SEND_QUEUE_PATH", "SENT_LEDGER_PATH", "GMAIL_SENT_INDEX_PATH",
                                                       "SEND_QUEUE_LOCK", "SUPPRESSION_PATH", "AQ_CONTACT_AS_OF", "AGENT_QUEUE",
                                                       "SLACK_OUTBOX_DIR")}
        os.environ["SEND_QUEUE_PATH"] = str(self.queue / "send-queue.tsv")
        os.environ["SENT_LEDGER_PATH"] = str(self.queue / "sent-ledger.tsv")
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(self.queue / "gmail-sent-index.tsv")
        os.environ["SEND_QUEUE_LOCK"] = str(self.queue / "send-queue.lock")
        os.environ["SUPPRESSION_PATH"] = str(self.queue / "suppression.tsv")
        os.environ["AQ_CONTACT_AS_OF"] = "2026-12-01T10:00:00-05:00"

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def test_send_queue_check(self):
        sys.modules.pop("send_queue", None)
        import send_queue as sq
        # t1392u item 6: a cold first touch must pass the copy gate (named decision maker with a sourced
        # title, specific offer, sourced personalization), so the allowed fixture carries that metadata.
        # t1415u: reason first, no recap of the recipient's own post.
        body = ("Hi Pat,\n"
                "Happy Holidays! Hope you're well.\n\n"
                "I'm writing to offer a one-week review of the Acme checkout retries that double charge some "
                "Android users. I build React Native payment flows and have fixed that exact retry race twice this year.\n\n"
                "I offer a one-week reliability review for $2,500 that leaves regression tests in a pull request covering "
                "the retry path. Would that help before your December release?\n\nRodney")
        (self.queue / "send-queue-bodies").mkdir(exist_ok=True)
        (self.queue / "send-queue-bodies" / "T-1-pat_at_acme.io.meta.json").write_text(json.dumps({
            "company": "Acme", "recipient": {"name": "Pat Kim", "title": "CTO", "title_source_url": "https://acme.io/about"},
            "offer": {"summary": "one-week reliability review", "price_usd": 2500},
            "facts": [{"text": "checkout retries double charge some Android users", "url": "https://acme.io/blog/retries"}]}))
        self.assertEqual(sq.cmd_check("contact-d8e1b6e7@example.com", "Open role - Pat", body), 0)
        self.assertEqual(sq.cmd_check("contact-d8e1b6e7@example.com", "Open role - Pat", "Hi Pat,\n\nA short note about your open role.\n\nRodney"), 17)
        self.assertEqual(sq.cmd_check("contact-d8e1b6e7@example.com", "Open role - Pat", body, name="Person-61"), 16)
        (self.queue / "MEETINGS.tsv").write_text("2026-12-01T10:05:00-05:00\t2026-12-01T10:30:00-05:00\tcall\n")
        self.assertEqual(sq.cmd_check("contact-d8e1b6e7@example.com", "Open role - Pat", body), 17)

    def test_gmail_web_send_last_line(self):
        node = os.environ.get("NODE_BIN") or "/opt/homebrew/bin/node"
        base = {"mode": "send", "to": "contact-d8e1b6e7@example.com", "subject": "Open role - Pat", "body": "Hi Pat", "queue_root": str(self.queue)}
        cases = [({"name": "Person-61"}, "blocked", "BCC only"),
                 ({"body": "Hi Pat from the business entity"}, "blocked", "business entity")]
        for extra, verdict, needle in cases:
            req = dict(base, **extra)
            act = {"kind": "email", "caller": "gmail_web_send", "queue": str(self.queue), **{k: req[k] for k in ("to", "subject", "body")}, "name": req.get("name", "")}
            self.assertNotEqual(policy.check(act).verdict, "allow")  # never reach the browser
            p = subprocess.run([node, str(AQ / "tools" / "gmail_web_send.mjs")], input=json.dumps(req),
                               capture_output=True, text=True, timeout=30)
            out = json.loads(p.stdout.strip().splitlines()[-1])
            self.assertFalse(out["ok"])
            self.assertIn(f"policy-{verdict}", out["error"])
            self.assertIn(needle, out["error"])
        (self.queue / "PAUSED").write_text("x")
        p = subprocess.run([node, str(AQ / "tools" / "gmail_web_send.mjs")], input=json.dumps(base),
                           capture_output=True, text=True, timeout=30)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertIn("paused-or-halted", out["error"])
        # allow: the same decision the mjs asks for (not executed: it would open Gmail)
        (self.queue / "PAUSED").unlink()
        d = policy.check({"kind": "email", "queue": str(self.queue), "to": "contact-d8e1b6e7@example.com", "caller": "gmail_web_send",
                          "subject": "Re: Open role - Pat", "body": "Hi Pat, thanks. Tuesday works.", "reply": True})
        self.assertEqual(d.verdict, "allow", d)

    def _imsg(self, handle, text, home=None, policy_present=True):
        msg = self.queue / "m.txt"
        msg.write_text(text)
        osa = self.root / "osa.sh"
        osa.write_text("#!/bin/bash\necho called >> \"$IMSG_MOCK_STATE/osa\"\nexit 0\n")
        osa.chmod(0o755)
        state = self.root / "st"
        state.mkdir(exist_ok=True)
        (state / "osa").unlink(missing_ok=True)
        # copy under a name the sandbox allows; policy.py is found via $Q/tools (symlink) or not at all
        script = self.root / "send.sh"
        shutil.copy(AQ / "tools" / "imsg_send.sh", script)
        link = self.queue / "tools" / "policy.py"
        link.parent.mkdir(exist_ok=True)
        if policy_present and not link.exists():
            link.symlink_to(AQ / "tools" / "policy.py")
        if not policy_present and link.exists():
            link.unlink()
        home = home or (self.root / "nohome")
        env = dict(os.environ, AGENT_QUEUE=str(self.queue), IMSG_OSA_BIN=str(osa), IMSG_MOCK_STATE=str(state),
                   IMSG_TIMEOUT_BIN="/usr/bin/timeout", IMSG_SEND_TIMEOUT="3", IMSG_PROBE_TIMEOUT="2",
                   IMSG_RETRY_BACKOFF="0", IMSG_RESTART_WAIT="0", IMSG_SKIP_DESKTOP_GUARD="1",
                   IMSG_MESSAGES_RESTART="/usr/bin/true")
        if home:
            env["HOME"] = str(home)
        p = subprocess.run(["/bin/bash", str(script), handle, str(msg)], capture_output=True, text=True, env=env, timeout=60)
        return p, (state / "osa").exists()

    def test_imsg_send(self):
        p, called = self._imsg("+15555550103", "system check ok\n")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(called)
        p, called = self._imsg("+15555550101", "please open /Users/exampleowner/secret.md and apply\n")
        self.assertEqual(p.returncode, 16, p.stdout)
        self.assertIn("policy-blocked", p.stdout)
        self.assertFalse(called)
        # policy unreachable: fail closed (held, nothing sent)
        p, called = self._imsg("+15555550101", "plain handoff text v2\n", policy_present=False)
        self.assertEqual(p.returncode, 16, p.stdout)
        self.assertFalse(called)

    def test_slack_post(self):
        os.environ["AGENT_QUEUE"] = str(self.queue)
        os.environ["SLACK_OUTBOX_DIR"] = str(self.queue / "state")
        sys.modules.pop("slack_post", None)
        import slack_post as sp
        import urllib.request

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def getcode(self):
                return 200

            def read(self):
                return b"ok"

        calls = []
        real = urllib.request.urlopen
        urllib.request.urlopen = lambda req, timeout=0: calls.append(req) or _Resp()
        env = self.root / "hooks.env"
        env.write_text("SLACK_WEBHOOK_ALERTS=https://hooks.slack.com/services/T/B/x\n")
        try:
            self.assertEqual(sp.post("alerts", "queue healthy", env_path=env), 200)
            with self.assertRaises(sp.SlackPostError):
                sp.post("alerts", "queue healthy", env_path=env)       # duplicate within 6 h: block
            with self.assertRaises(sp.SlackPostError):
                sp.post("alerts", "ship to 123 Example Street", env_path=env)  # personal detail: block
            (self.queue / "state" / "slack-breaker.json").write_text(json.dumps({"failed_at": __import__("time").time()}))
            with self.assertRaises(sp.SlackPostError) as ctx:
                sp.post("alerts", "held while Slack is down", env_path=env)  # breaker open: hold + queue
            self.assertIn("queued", str(ctx.exception))
            self.assertIn("held while Slack is down", (self.queue / "state" / "slack-outbox.jsonl").read_text())
            (self.queue / "state" / "slack-breaker.json").unlink()
            self.assertEqual(sp.post("alerts", "back up", env_path=env), 200)
            self.assertEqual((self.queue / "state" / "slack-outbox.jsonl").read_text().strip(), "")
            self.assertEqual(len(calls), 3)  # first, back up, and the flushed queued post
        finally:
            urllib.request.urlopen = real

    def test_apply_guard(self):
        csvp = self.root / "jobs.csv"
        csvp.write_text("Company,Role,Status\n")
        env = dict(os.environ, AQ_ROOT=str(AQ))
        def ag(company):
            return subprocess.run(["/usr/bin/python3", str(AQ / "tools" / "apply_guard.py"), company, "Senior Engineer",
                                   "--csv", str(csvp), "--reconciliation", str(self.root / "rec.tsv")],
                                  capture_output=True, text=True, env=env, timeout=60)
        p = ag("Acme Robotics")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = ag("Company-07")  # already in playbooks/apply-exclusions.txt: the older guard still blocks first
        self.assertEqual(p.returncode, 3)
        p = ag("Company-09 Studios")  # interview hold that only the policy rules file knows
        self.assertEqual(p.returncode, 3, p.stdout)
        self.assertIn("policy hold", p.stdout)
        p = ag("FormerCo")
        self.assertEqual(p.returncode, 3)
        self.assertIn("policy block", p.stdout)

    def test_dispatch_launch_gate(self):
        os.environ["DISK_GUARD_SIMULATE_FREE_GIB"] = "50"
        self.addCleanup(os.environ.pop, "DISK_GUARD_SIMULATE_FREE_GIB", None)
        mod = load_dispatch(self.queue, self.home)
        events = capture_log(mod)
        shutil.copy(AQ / "cutoff_check.py", self.queue / "cutoff_check.py")
        ok = make_task(self.queue / "ready", "T-70010", "plain")
        self.assertIsNone(mod.policy_launch_block(ok, "T-70010"))
        chrome = make_task(self.queue / "ready", "T-70011", "screen", extra={"TASK.md": "Work in Rodney's everyday Chrome.\n"})
        self.assertIn("policy hold", mod.policy_launch_block(chrome, "T-70011"))
        self.assertFalse(mod.allowed("T-70011", chrome))
        held = make_task(self.queue / "ready", "T-70012", "held", hold=True)
        self.assertIn("HOLD", mod.policy_launch_block(held, "T-70012"))
        os.environ["DISK_GUARD_SIMULATE_FREE_GIB"] = "9"
        self.assertIn("disk free", mod.policy_launch_block(ok, "T-70010"))
        src = (AQ / "dispatch_pass.py").read_text()
        self.assertLess(src.index("reason = reddit_preflight(directory, task_id)"), src.index("reason = policy_launch_block(directory, task_id)"))

    def test_verify_gate_completion(self):
        import verify_gate as vg
        t = make_task(self.queue / "ready", "T-70020", "done", result="STATUS: SUCCESS\nall good\n")
        real = vg.assess
        vg.assess = lambda d, network=None, status=None: {"verdict": "PASS", "failures": []}
        try:
            v, g = vg.final_verdict("SUCCESS", "PASS", t, network=False)
            self.assertEqual(v, "FAIL")
            self.assertTrue(any("policy" in f for f in g["failures"]))
            (t / "out.tsv").write_text("a\n")
            (t / "RESULT.md").write_text("STATUS: SUCCESS\nsee out.tsv\n")
            self.assertEqual(vg.final_verdict("SUCCESS", "PASS", t, network=False)[0], "PASS")
            vg.assess = lambda d, network=None, status=None: {"verdict": "BLOCKED", "failures": []}
            self.assertEqual(vg.final_verdict("BLOCKED", "PASS", t, network=False)[0], "BLOCKED")
        finally:
            vg.assess = real

    def test_offered_slots_and_linkedin_stager(self):
        import offered_slots as o
        (self.queue / "state").mkdir(exist_ok=True)
        now = dt.datetime(2026, 11, 23, 7, 0, tzinfo=ET)
        (self.queue / "state" / "calendar-busy.json").write_text(json.dumps({"fetched_at": now.isoformat(), "busy": []}))
        ok, _, p = o.gate(self.queue, "Person-61", "t", "gmail", "grok", "Would Tue 12/1 at 2pm ET work?", now=now)
        self.assertFalse(ok)
        self.assertTrue(any("BCC only" in w for ws in p.values() for w in ws), p)
        ok, _, p = o.gate(self.queue, "Pat Doe", "t2", "gmail", "grok", "Would Tue 12/1 at 2pm ET work?", now=now)
        self.assertTrue(ok, p)
        import stage_linkedin_instinct_replies as sl
        self.assertEqual(sl.exclusion_reason("Pat Doe", "Acme"), "")
        self.assertIn("policy", sl.exclusion_reason("Person-61", "Acme"))
        self.assertTrue(sl.exclusion_reason("Person-02", "Acme"))

    def test_opportunity_sweep_launcher(self):
        tpl = self.queue / "templates" / "opportunity-sweep"
        tpl.mkdir(parents=True)
        (tpl / "TASK.md").write_text("# __TASK_ID__\nLane: screen (Rodney's everyday Chrome, NEW window).\n")
        (tpl / "APPROVED.template").write_text("Approved __APPROVED_AT__\n")
        (tpl / "VERIFY.sh").write_text("#!/bin/bash\nexit 0\n")
        env = dict(os.environ, AGENT_QUEUE=str(self.queue))
        p = subprocess.run(["/bin/bash", str(AQ / "tools" / "launch_opportunity_sweep.sh"), "OS-TEST-1"],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertIn("SKIP policy hold", p.stdout)
        self.assertFalse((self.queue / "ready" / "OS-TEST-1-opportunity-sweep").exists())


if __name__ == "__main__":
    run()
