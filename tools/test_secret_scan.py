#!/usr/bin/env python3
import sys, tempfile, io, contextlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import secret_scan as s
fake = "ghp_" + "A" * 36
assert s.scan_text("token " + fake) == [(1, "github_token")]
assert s.scan_text("password = Hx9!kq2-zzQ")[0][1] == "password_assignment"  # secret-scan: ignore
assert s.scan_text("secret = os.environ.get(KEY)") == []
assert s.scan_text("secret = token_value") == []
assert s.scan_text("password: $LASTPASS_REF") == []
assert s.scan_text("store secrets in LastPass only") == []
assert s.scan_text(fake + "  # secret-scan: ignore") == []
with tempfile.TemporaryDirectory() as d:
    Path(d, "a.md").write_text("ok\nkey " + fake + "\n")
    Path(d, "b.md").write_text("clean\n")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = s.main([d])
    out = buf.getvalue()
    assert rc == 1 and "a.md:2: possible github_token" in out
    assert fake not in out, "value must never be printed"
    with contextlib.redirect_stdout(io.StringIO()):
        assert s.main([str(Path(d, "b.md"))]) == 0
assert s.scan_text("secret = self.a or b", code=True) == []
assert s.scan_text("secret = 'Hx9!kq2-zzQ'", code=True)[0][1] == "password_assignment"  # secret-scan: ignore
print("test_secret_scan: OK")
