"""Proof gate (core/verify.py) edge cases.

The gate decides whether a ticket is done. It must return a verdict for any
RESULT.json a runner leaves behind, never raise, because dispatch.run_once calls
it outside its runner try/except and a crash would leave the ticket in running.
"""
import json
import os
import unittest

from _base import CoreCase
from core import dispatch, verify
from core.ticketqueue import TicketQueue

FILE_OK = {"type": "file", "path": "out.md"}


class ProofGateTests(CoreCase):
    def wd(self, result=None, files=None):
        d = self.cfg.state_dir / "work" / "t"
        d.mkdir(parents=True, exist_ok=True)
        for k, v in (files or {}).items():
            (d / k).parent.mkdir(parents=True, exist_ok=True)
            (d / k).write_text(v)
        if result is not None:
            body = result if isinstance(result, (str, bytes)) else json.dumps(result)
            (d / "RESULT.json").write_bytes(body if isinstance(body, bytes) else body.encode())
        return d

    def verdict(self, result, files=None):
        return verify.assess(self.wd(result, files))

    # Malformed RESULT.json: FAIL, never an exception.

    def test_unreadable_result_files_fail(self):
        self.assertEqual(self.verdict(b"\xff\xfe\x00bad")["verdict"], verify.FAIL)
        d = self.wd()
        (d / "RESULT.json").unlink(missing_ok=True)
        (d / "RESULT.json").mkdir()
        a = verify.assess(d)
        self.assertEqual(a["verdict"], verify.FAIL)
        self.assertIn("unreadable", a["reasons"][0])

    def test_non_object_result_fails(self):
        for body in ([], ["SUCCESS"], "null", "42", '"SUCCESS"'):
            with self.subTest(body=body):
                a = self.verdict(body)
                self.assertEqual(a["verdict"], verify.FAIL)
                self.assertIsNone(a["result"])

    def test_proof_wrong_shape_fails(self):
        cases = {
            "string": "out.md",
            "dict": FILE_OK,
            "list of strings": ["out.md"],
            "list with null": [FILE_OK, None],
            "list of numbers": [1],
        }
        for name, proof in cases.items():
            with self.subTest(name):
                a = self.verdict({"status": "SUCCESS", "proof": proof}, {"out.md": "hi"})
                self.assertEqual(a["verdict"], verify.FAIL, a)

    def test_outbound_wrong_shape_fails_even_with_good_proof(self):
        for outbound in ("to me", {"to": "me@example.com"}, ["to me"]):
            with self.subTest(outbound=outbound):
                a = self.verdict({"status": "SUCCESS", "proof": [FILE_OK], "outbound": outbound}, {"out.md": "hi"})
                self.assertEqual(a["verdict"], verify.FAIL, a)

    # Status handling.

    def test_status_is_case_insensitive(self):
        self.assertEqual(self.verdict({"status": "success", "proof": [FILE_OK]}, {"out.md": "hi"})["verdict"], verify.PASS)
        self.assertEqual(self.verdict({"status": "blocked"})["verdict"], verify.BLOCKED)

    def test_failed_missing_and_unknown_status_fail(self):
        for res in ({"status": "FAILED", "proof": [FILE_OK]}, {"proof": [FILE_OK]}, {"status": "DONE", "proof": [FILE_OK]}):
            with self.subTest(res=res):
                self.assertEqual(self.verdict(res, {"out.md": "hi"})["verdict"], verify.FAIL)

    def test_blocked_reason_defaults_when_blocker_missing(self):
        self.assertEqual(self.verdict({"status": "BLOCKED"})["reasons"], ["agent reported BLOCKED"])
        self.assertEqual(self.verdict({"status": "BLOCKED", "blocker": "2FA"})["reasons"], ["2FA"])

    def test_blocked_wins_over_proof(self):
        a = self.verdict({"status": "BLOCKED", "proof": [FILE_OK]}, {"out.md": "hi"})
        self.assertEqual(a["verdict"], verify.BLOCKED)

    # Proof item types.

    def test_file_proof_edges(self):
        self.assertEqual(self.verdict({"status": "SUCCESS", "proof": [FILE_OK]}, {"out.md": ""})["verdict"], verify.FAIL)
        d = self.wd({"status": "SUCCESS", "proof": [{"type": "file", "path": "sub"}]})
        (d / "sub").mkdir(exist_ok=True)
        self.assertEqual(verify.assess(d)["verdict"], verify.FAIL)
        self.assertEqual(self.verdict({"status": "SUCCESS", "proof": [{"type": "file"}]})["verdict"], verify.FAIL)
        self.assertEqual(self.verdict({"status": "SUCCESS", "proof": [{"type": "file", "path": "a/b.md"}]},
                                      {"a/b.md": "x"})["verdict"], verify.PASS)

    def test_absolute_and_symlinked_paths_outside_workdir_fail(self):
        outside = self.tmp / "outside.md"
        outside.write_text("secret")
        a = self.verdict({"status": "SUCCESS", "proof": [{"type": "file", "path": str(outside)}]})
        self.assertEqual(a["verdict"], verify.FAIL)
        self.assertIn("outside workdir", a["reasons"][0])
        d = self.wd({"status": "SUCCESS", "proof": [{"type": "file", "path": "link.md"}]})
        os.symlink(outside, d / "link.md")
        a = verify.assess(d)
        self.assertEqual(a["verdict"], verify.FAIL)
        self.assertIn("outside workdir", a["reasons"][0])

    def test_url_proof(self):
        for url in ("https://example.com/pr/1", "http://example.com"):
            with self.subTest(url=url):
                self.assertEqual(self.verdict({"status": "SUCCESS", "proof": [{"type": "url", "url": url}]})["verdict"], verify.PASS)
        for url in ("ftp://example.com", "javascript:alert(1)", "example.com", "", None):
            with self.subTest(url=url):
                self.assertEqual(self.verdict({"status": "SUCCESS", "proof": [{"type": "url", "url": url}]})["verdict"], verify.FAIL)

    def test_command_proof(self):
        ok = {"type": "command", "cmd": "pytest", "output": "3 passed"}
        self.assertEqual(self.verdict({"status": "SUCCESS", "proof": [ok]})["verdict"], verify.PASS)
        for bad in (dict(ok, output="  \n"), dict(ok, cmd=""), {"type": "command", "output": "x"}, {"type": "command", "cmd": "ls"}):
            with self.subTest(bad=bad):
                self.assertEqual(self.verdict({"status": "SUCCESS", "proof": [bad]})["verdict"], verify.FAIL)

    def test_unknown_or_missing_type_fails(self):
        for item in ({"type": "screenshot", "path": "out.md"}, {"path": "out.md"}, {}):
            with self.subTest(item=item):
                self.assertEqual(self.verdict({"status": "SUCCESS", "proof": [item]}, {"out.md": "hi"})["verdict"], verify.FAIL)

    def test_one_bad_item_fails_and_every_bad_item_is_reported(self):
        res = {"status": "SUCCESS", "proof": [FILE_OK, {"type": "url", "url": "nope"}, {"type": "file", "path": "gone.md"}]}
        a = self.verdict(res, {"out.md": "hi"})
        self.assertEqual(a["verdict"], verify.FAIL)
        self.assertEqual(len(a["reasons"]), 2)
        self.assertEqual(a["result"]["status"], "SUCCESS")

    def test_empty_proof_containers_count_as_nothing_produced(self):
        for res in ({"status": "SUCCESS", "proof": [], "outbound": []}, {"status": "SUCCESS", "proof": None},
                    {"status": "SUCCESS", "proof": {}, "outbound": ""}):
            with self.subTest(res=res):
                self.assertEqual(self.verdict(res)["verdict"], verify.EMPTY)


class ProofGateDispatchTests(CoreCase):
    """A malformed RESULT.json must end as a failed ticket, not crash the run pass."""

    def test_malformed_proof_fails_ticket_instead_of_crashing(self):
        q = TicketQueue(self.cfg.state_dir)
        t = q.create("write a note", lane="default")

        def bad_runner(name, prompt, workdir, ticket, pack):
            (workdir / "RESULT.json").write_text(json.dumps({"status": "SUCCESS", "proof": ["out.md"]}))
            return {"runner": "bad"}

        out = dispatch.run_once(self.cfg, self.pack, runner_fn=bad_runner)
        self.assertEqual(out["action"], "ran")
        self.assertEqual(out["verdict"], verify.FAIL)
        self.assertEqual(q.get(t["id"])["state"], "failed")


if __name__ == "__main__":
    unittest.main()
