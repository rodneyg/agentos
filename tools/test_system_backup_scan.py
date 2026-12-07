#!/usr/bin/env python3
"""Guard for the 3 AM git mirror secret scan (Dec 5 2026 failure: 416 hits, none a stored credential).

Run: python3 tools/test_system_backup_scan.py
Covers:
  1. batch project clones (state/batches/*/shared/*) are excluded, batch metadata is not.
  2. the allowlist stays narrow: path:line entries only, no wildcards, and the one ghp_ shaped test string is
     proven fake by its GitHub token checksum (a real token passes the checksum, so the entry cannot hide one).
  3. a planted real shaped secret is still caught (the exclusion did not weaken the scanner).
  4. live selection from the real tree scans clean (skipped when AQ_BACKUP_SKIP_LIVE=1).
"""
import os, re, sys, tempfile, unittest, zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import system_backup as sb  # noqa: E402

B62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def github_token_checksum_ok(body36):
    c, out = zlib.crc32(body36[:30].encode()), ""
    while c:
        c, r = divmod(c, 62)
        out = B62[r] + out
    return out.rjust(6, "0") == body36[30:]


class BackupScanGuard(unittest.TestCase):
    def test_batch_clones_excluded_metadata_kept(self):
        files = [(Path("/x"), "agent-queue/state/batches/B-1/shared/SafeDose/lib/firebase.ts", 1),
                 (Path("/x"), "agent-queue/state/batches/B-1/shared/vouch/tests/admin.test.ts", 1),
                 (Path("/x"), "agent-queue/state/batches/B-1/manifest.json", 1),
                 (Path("/x"), "agent-queue/state/batches/B-1/leader.log", 1),
                 (Path("/x"), "agent-queue/tools/system_backup.py", 1)]
        skipped = {}
        kept = [f[1] for f in sb.apply_exclude(files, skipped)]
        self.assertEqual(skipped.get("listed-exclude"), 2)
        self.assertIn("agent-queue/state/batches/B-1/manifest.json", kept)
        self.assertIn("agent-queue/tools/system_backup.py", kept)
        self.assertFalse([k for k in kept if "/shared/" in k])

    def test_allowlist_is_narrow(self):
        allow = sb.load_allow()
        for e in allow:
            self.assertRegex(e, r"^[\w./-]+:\d+$", "allowlist entries must be exact path:line, got %r" % e)
            self.assertNotIn("*", e)
            self.assertFalse(e.startswith("state/batches"), "batch clones are excluded, not allowlisted")

    def test_allowlisted_ghp_string_is_fake(self):
        rel, line = "tools/test_lookup_cache.py", 9
        if "%s:%d" % (rel, line) not in sb.load_allow():
            self.skipTest("entry not present")
        text = (sb.Q / rel).read_text().splitlines()[line - 1]
        toks = re.findall(r"ghp_([A-Za-z0-9]{36})", text)
        self.assertTrue(toks, "allowlisted line no longer has the ghp_ string; remove the allowlist entry")
        for t in toks:
            self.assertFalse(github_token_checksum_ok(t), "allowlisted ghp_ string passes the GitHub checksum: treat as real")

    def test_planted_secret_still_caught(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.md"
            body = "A" * 30
            c, out = zlib.crc32(body.encode()), ""
            while c:
                c, r = divmod(c, 62)
                out = B62[r] + out
            p.write_text("token ghp_%s%s\n" % (body, out.rjust(6, "0")))
            hits = sb.scan_files([(p, "agent-queue/tools/planted.md", 1)])
            self.assertEqual([h[2] for h in hits], ["github_token"])

    @unittest.skipIf(os.environ.get("AQ_BACKUP_SKIP_LIVE") == "1", "live scan skipped")
    def test_live_selection_scans_clean(self):
        files, skipped = sb.select_files()
        files = sb.drop_binary(sb.apply_exclude(files, skipped), skipped)
        hits = sb.scan_files(files)
        self.assertEqual(hits[:5], [], "backup secret scan would abort: %d hit(s), first 5 shown (path, line, pattern)" % len(hits))


if __name__ == "__main__":
    unittest.main()
