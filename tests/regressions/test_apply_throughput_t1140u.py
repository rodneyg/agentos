"""Incident t1140u (Nov 22 2026): confirmed applications fell from 50 (Nov 19) to 8 (Nov 20) and 7 (Nov 21).

Causes covered here, each with a check that fails on the old code or template:
1. Runner prompts said "never edit shared files except locked appends", so apply agents refused
   apply-locks/ and resumes/ writes (T-11543, T-11567, T-10610 blocked). headless.sh was fixed Nov 22
   5:28 AM; screen.sh still had the old line.
2. Screen-apply tickets told agents to work in Rodney's everyday Chrome, which is off limits. Preflight
   correctly refused, so 9 of 40 overnight screen tickets ended BLOCKED with no route forward.
3. Account, login and captcha rows were routed to screen-apply-backlog-1120.tsv, which Instinct's batch
   builder never read. Only one Instinct batch went out Nov 21 (T-10013, 4 of 4 confirmed).
4. The T-2413 apply VERIFY asserted >= 5 rows, so T-11578 (4 candidates, Stitch Fix and Company-14
   confirmed) was marked BLOCKED.
5. The salary floor is $170K (Rodney t1140u). Old filters used $180K and $200K.
"""
import csv
import datetime as dt
import json
import subprocess
from pathlib import Path
from _rt import AQ, Base, run
import apply_stager
import build_batch
import seed_next_queue

FRAGS = ("apply-locks/", "resumes/<company>-<role-slug>/", "playwright-flows/runs/", "TASK.md wins")
OLD_PROMPT = ("Isolation: work only in this task folder and a temp dir you create under it with mktemp. "
              "Never edit shared files except by appending with a lock (python3 fcntl.flock, or flock if present) "
              "for logs, TSVs, and Sheets. Browser work uses a new Chrome window of your own")


def prompt_allows_apply_writes(line):
    return all(f in line for f in FRAGS)


def prompt_line(script, var):
    """Return the runner prompt body, including a heredoc when the script uses one."""
    text = (AQ / script).read_text()
    marker = f'read -r -d "" {var} <<'
    if marker in text:
        start = text.find(marker)
        nl = text.find('\n', start)
        end = text.find('\nPROMPT_EOF', nl)
        if nl > 0 and end > nl:
            return text[nl + 1:end]
    return next(l for l in text.splitlines() if l.startswith(var + '='))


class ApplyThroughput(Base):
    def test_runner_prompts_allow_apply_shared_writes(self):
        self.assertFalse(prompt_allows_apply_writes(OLD_PROMPT), "check must fail on the old prompt")
        for script, var in (("headless.sh", "HL_PROMPT"), ("screen.sh", "SCREEN_PROMPT")):
            self.assertTrue(prompt_allows_apply_writes(prompt_line(script, var)), script)

    def test_screen_apply_never_uses_everyday_chrome(self):
        rules = seed_next_queue.rules("T-1", "screen")
        self.assertNotIn("window of Rodney's everyday Chrome (signed in)", rules)
        self.assertIn("Never open, focus, or use Rodney's", rules)
        self.assertNotIn("needs Rodney's everyday Chrome", seed_next_queue.SCREEN_APPLY_EXTRA)
        self.assertIn("instinct", seed_next_queue.SCREEN_APPLY_EXTRA)
        self.assertIn("never open, focus, or use Rodney's everyday Chrome", prompt_line("screen.sh", "SCREEN_PROMPT"))
        backlogs = (AQ / "tools/overnight_backlogs.py").read_text()
        self.assertNotIn("needs Rodney's \"\n                    \"everyday Chrome", backlogs)
        self.assertIn("screen_backlog.py instinct", backlogs)

    def test_salary_floor_is_170k(self):
        self.assertEqual(build_batch.SALARY_FLOOR, 170000)
        self.assertFalse(build_batch.low_pay("$150K - $175K"))
        self.assertTrue(build_batch.low_pay("$140K - $165K"))
        for rel in ("tools/overnight_backlogs.py", "tools/seed_next_queue.py"):
            text = (AQ / rel).read_text()
            self.assertNotIn("below $180k", text, rel)
            self.assertIn("below $170k", text, rel)
        self.assertIn("$170k minimum base", (AQ / "application_answers.md").read_text())

    def test_verify_counts_candidates_not_five(self):
        old = ("python3 - <<'VPY'\nimport csv\nfrom pathlib import Path\n"
               "rows=list(csv.DictReader(open('apply.tsv',encoding='utf-8-sig'),delimiter='\\t'))\n"
               "assert len(rows)>=5, ('rows',len(rows))\nprint('ROWS OK')\nVPY\n")
        new = apply_stager.fix_verify_row_count(old)
        self.assertNotIn(">=5", new)
        folder = self.root / "t"
        folder.mkdir()
        (folder / "candidates.tsv").write_text("company\ttitle\turl\n" + "".join(f"C{i}\tR\tu{i}\n" for i in range(4)))
        (folder / "apply.tsv").write_text("company\tstatus\n" + "".join(f"C{i}\tapplied\n" for i in range(4)))
        ok = subprocess.run(["/bin/bash", "-c", new], cwd=folder, capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        bad = subprocess.run(["/bin/bash", "-c", old], cwd=folder, capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0, "old template must fail on 4 candidates")
        (folder / "apply.tsv").write_text("company\tstatus\nC0\tapplied\n")
        short = subprocess.run(["/bin/bash", "-c", new], cwd=folder, capture_output=True, text=True)
        self.assertNotEqual(short.returncode, 0, "a missing candidate row must still fail")

    def _backlogs(self):
        h = self.queue / "handoffs"
        h.mkdir(exist_ok=True)
        hdr = "company\trole\turl\tcategory\treason\ttailored_pdf\n"
        (h / "screen-apply-backlog-1120.tsv").write_text(
            hdr
            + "Pax8\tStaff Software Engineer\thttps://pax8inc.wd12.myworkdayjobs.com/x/job/R-1\tse\tWorkday account sign-in required\t/p.pdf\n"
            + "Runway\tPlatform Engineer\thttps://jobs.ashbyhq.com/Runway/1\tse\treCAPTCHA\t/p.pdf\n"
            + "FanFix\tMobile Engineer\thttps://fanfix.applytojob.com/1\tse\tbase pay below $170k\t/p.pdf\n"
            + "Plain\tEngineer\thttps://plain.example/1\tse\tfile upload preferred\t/p.pdf\n")
        (h / "instinct-apply-backlog.tsv").write_text(
            hdr + "Level\tSoftware Engineer\thttps://jobs.gem.com/level/1\tinstinct\tGem hCaptcha\t-\n")
        return h

    def test_instinct_reads_screen_and_instinct_backlogs(self):
        build_batch.H = self._backlogs()
        rows = build_batch.screen_backlog_rows()
        names = [r["company"] for r in rows]
        self.assertIn("Pax8", names)
        self.assertIn("Level", names)
        self.assertNotIn("FanFix", names, "salary skips stay skipped")
        self.assertNotIn("Plain", names, "rows without a login or captcha reason stay on the screen lane")

    def test_instinct_handoff_staged_once_without_paths(self):
        build_batch.H = self._backlogs()
        h = self.queue / "handoffs"
        with (h / "screen-apply-backlog-1120.tsv").open("a") as fh:
            fh.write("CDW\tSenior AI Engineer\thttps://cdw.wd5.myworkdayjobs.com/x/job/R-2\tse\tWorkday account creation required\t/p.pdf\n")
        import overnight_topup as ot
        ot._alloc = lambda n, q, home=None: list(range(90000, 90000 + n))
        when = dt.datetime(2026, 11, 22, 9, 0)
        first = apply_stager.maybe_stage_instinct(self.queue, self.home, when, dry_run=False)
        self.assertEqual(first["action"], "staged", first)
        folder = next((self.queue / "next-queue").glob("T-*-handoff-instinct-apply-*"))
        task = (folder / "TASK.md").read_text()
        self.assertIn("build_batch.py instinct --task " + folder.name.split("-")[0] + "-" + folder.name.split("-")[1], task)
        self.assertIn("$170k", task)
        self.assertIn("Never put Mini file paths", task)
        self.assertNotIn("~/agent-queue", task)
        self.assertNotIn("file://", task)
        self.assertFalse((folder / "instinct-message.txt").exists(), "message is written by the ticket, not the stager")
        self.assertNotIn("Write drafts to evidence/draft.md and stop", task)
        self.assertIn("Never Ashby", task)
        again = apply_stager.maybe_stage_instinct(self.queue, self.home, when + dt.timedelta(hours=3))
        self.assertEqual(again["action"], "skip")
        self.assertIn("open", again["reason"])

    def test_instinct_stager_honors_meeting_pause_and_cooldown(self):
        build_batch.H = self._backlogs()
        with (self.queue / "handoffs" / "screen-apply-backlog-1120.tsv").open("a") as fh:
            fh.write("CDW\tSenior AI Engineer\thttps://cdw.wd5.myworkdayjobs.com/x/job/R-2\tse\tWorkday account creation required\t/p.pdf\n")
        (self.queue / "MEETING_PAUSE").write_text("pause\n")
        when = dt.datetime(2026, 11, 22, 9, 0)
        paused = apply_stager.maybe_stage_instinct(self.queue, self.home, when)
        self.assertEqual(paused["action"], "skip")
        self.assertEqual(paused["reason"], "paused")
        (self.queue / "MEETING_PAUSE").unlink()
        import overnight_topup as ot
        ot._alloc = lambda n, q, home=None: list(range(91000, 91000 + n))
        first = apply_stager.maybe_stage_instinct(self.queue, self.home, when, dry_run=False)
        self.assertEqual(first["action"], "staged", first)
        # Remove the open ticket but keep the cooldown timestamp.
        import shutil
        for folder in (self.queue / "next-queue").glob("T-*-handoff-instinct-apply-*"):
            shutil.rmtree(folder)
        cooled = apply_stager.maybe_stage_instinct(self.queue, self.home, when + dt.timedelta(minutes=2))
        self.assertEqual(cooled["action"], "skip")
        self.assertIn("cooldown", cooled["reason"])


if __name__ == "__main__":
    run()
