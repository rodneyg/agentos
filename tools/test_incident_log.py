#!/usr/bin/env python3
import contextlib, io, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import incident_log as il
import delegation_log as dl


def run(mod, q, *argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = mod.main(["--queue", str(q)] + list(argv))
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
            err.write(str(e.code))
    return rc, out.getvalue(), err.getvalue()


def rec(q, **kw):
    a = dict(title="Thing broke", did="D-0001", rc="Cause A", wnc="No alarm", fix="Changed X", conf="Because Y", vs="pending")
    a.update(kw)
    args = ["record", "--title", a["title"], "--root-cause", a["rc"], "--why-not-caught", a["wnc"], "--fix", a["fix"],
            "--confidence", a["conf"], "--verify-status", a["vs"], "--keywords", "alpha,beta,gamma"]
    if a.get("did"):
        args += ["--delegation-id", a["did"]]
    for k in ("verify_check", "verify_result"):
        if a.get(k):
            args += ["--" + k.replace("_", "-"), a[k]]
    return run(il, q, *args)


def newq():
    d = Path(tempfile.mkdtemp())
    (d / "state").mkdir()
    rc, out, _ = run(dl, d, "add", "--task", "t", "--task-type", "x", "--bot", "codex", "--tool", "t", "--delegated-by", "me")
    assert out.strip() == "D-0001", out
    return d


def test_record_links_delegation():
    q = newq()
    rc, out, err = rec(q)
    assert rc == 0 and out.splitlines()[0] == "L-0001", (out, err)
    ev = [r for r in dl.current(dl.read_rows(q)) if r["id"] == "D-0001"][0]["evidence"]
    assert "learning L-0001" in ev
    assert run(il, q, "validate")[0] == 0


def test_passed_needs_check_and_result():
    q = newq()
    rc, out, err = rec(q, vs="passed")
    assert rc != 0 and "needs verify_check" in err
    rc, out, err = rec(q, vs="passed", verify_check="ran test", verify_result="ok 3 of 3")
    assert rc == 0, err


def test_pending_rejects_result():
    q = newq()
    rc, out, err = rec(q, verify_result="fake")
    assert rc != 0 and "pending verification must not carry a result" in err


def test_dash_and_secret_rejected():
    q = newq()
    assert rec(q, fix="a \u2014 b")[0] != 0
    assert rec(q, fix="password: hunter2")[0] != 0


def test_prior_attempts_found_and_amend_verify_append_only():
    q = newq()
    (q / "LESSONS.md").write_text("- 2020-01-01 | alpha beta thing happened before and gamma fix tried\n")
    rc, out, err = rec(q)
    assert rc == 0 and "earlier matching" in out, out
    row = il.current(il.read_rows(q))[0]
    assert row["repeat"] == "candidate" and "LESSONS.md:1" in row["prior_refs"]
    assert run(il, q, "amend", "L-0001", "--repeat", "yes", "--prior-attempts", "tried once")[0] == 0
    assert run(il, q, "verify", "L-0001", "--status", "passed", "--check", "c", "--result", "r")[0] == 0
    revs = [r["rev"] for r in il.read_rows(q)]
    assert revs == ["1", "2", "3"], revs
    cur = il.current(il.read_rows(q))[0]
    assert cur["repeat"] == "yes" and cur["verify_status"] == "passed"
    assert run(il, q, "validate")[0] == 0


def test_unknown_root_cause_flags_review():
    q = newq()
    rc, out, err = run(il, q, "record", "--title", "x broke", "--fix", "f", "--confidence", "c", "--verify-status", "pending",
                       "--why-not-caught", "w", "--no-link")
    assert rc == 0, err
    r = il.current(il.read_rows(q))[0]
    assert r["root_cause"].startswith("UNKNOWN") and r["review"] == "needed"


if __name__ == "__main__":
    n = 0
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); n += 1
    print(f"test_incident_log: OK ({n} tests)")
