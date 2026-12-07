#!/usr/bin/env python3
"""COS-284 test for tools/send_letter: dry run, mock PostGrid server (test and live), guards. No network, no real mail."""
import json, os, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

TOOL = Path(__file__).resolve().parent / "send_letter"
SEEN = []


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        SEEN.append({"path": self.path, "key": self.headers.get("x-api-key"), "ctype": self.headers.get("Content-Type", ""),
                     "idem": self.headers.get("idempotency-key"), "body": body})
        out = json.dumps({"id": "letter_mock123", "status": "ready", "live": bool(self.headers.get("x-api-key", "").startswith("live")), "url": "https://example.invalid/prev"}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)

    def do_GET(self):
        SEEN.append({"path": self.path, "key": self.headers.get("x-api-key"), "method": "GET", "ua": self.headers.get("User-Agent", "")})
        ok = self.headers.get("x-api-key", "").startswith("test")
        out = b'{"object":"list","data":[]}' if ok else b'{"error":"bad key"}'
        self.send_response(200 if ok else 401); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)

    def log_message(self, *a):
        pass


def run(q, args, env=None):
    e = dict(os.environ, AQ_ROOT=str(q)); e.pop("POSTGRID_TEST_API_KEY", None); e.pop("POSTGRID_LIVE_API_KEY", None)
    e["AQ_NO_LASTPASS"] = "1"; e["AQ_REGISTRY"] = str(Path(q) / "reg.csv"); e.pop("AGENT_NAME", None)
    e.update(env or {})
    p = subprocess.run([sys.executable, str(TOOL)] + args, capture_output=True, text=True, env=e, timeout=60)
    return p.returncode, p.stdout, p.stderr


def main():
    bad = []
    def check(name, ok, extra=""):
        print(("PASS " if ok else "FAIL ") + name + (" " + str(extra) if (extra and not ok) else ""))
        if not ok: bad.append(name)
    srv = HTTPServer(("127.0.0.1", 0), H); port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/print-mail/v1"
    with tempfile.TemporaryDirectory() as td:
        q = Path(td)
        (q / "reg.csv").write_text("bot,role,allowed_tools,owner_login,secrets_folder,notes,roles\nCodex,Operator,PostGrid,x,x,x,agent-mailer\nViewerBot,Viewer,Drive,x,none,x,\n")
        pdf = q / "l.pdf"
        pdf.write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n3 0 obj<</Type/Page/Parent 2 0 R>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")
        (q / "config").mkdir()
        (q / "config" / "postgrid-sender.json").write_text(json.dumps({"firstName": "Test", "lastName": "Sender", "addressLine1": "1 Test Way", "city": "Detroit", "provinceOrState": "MI", "postalOrZip": "48201", "countryCode": "US"}))
        to = ["--to-name", "Jane Doe", "--to-line1", "123 Main St", "--to-city", "Detroit", "--to-state", "MI", "--to-zip", "48201"]
        base_args = ["--pdf", str(pdf)] + to + ["--api-base", base]
        rc, out, err = run(q, base_args + ["--json"])
        d = json.loads(out)
        check("no key falls back to dry run, exit 0, nothing sent", rc == 0 and d["status"] == "dry-run" and not SEEN and any("API key" in m for m in d["missing"]), (rc, out, err))
        check("cost reported 1.06 first class one page", d["estimated_cost_usd"] == 1.06 and d["pages"] == 1)
        rc, out, _ = run(q, base_args + ["--certified", "--json", "--dry-run"])
        check("certified estimate 8.00", json.loads(out)["estimated_cost_usd"] == 8.0)
        rc, out, err = run(q, base_args + ["--json"], {"POSTGRID_TEST_API_KEY": "test_abc"})
        d = json.loads(out)
        ok = rc == 0 and d["status"] == "created" and d["letter_id"] == "letter_mock123" and d["estimated_cost_usd"] == 0.0 and d["would_cost_live_usd"] == 1.06
        check("test mode creates a letter against the mock API, cost 0 test / 1.06 live", ok, (rc, out, err))
        s = SEEN[-1] if SEEN else {}
        body = s.get("body", b"")
        check("request path, key header, multipart, pdf and nested fields", s.get("path") == "/print-mail/v1/letters" and s.get("key") == "test_abc"
              and "multipart/form-data" in s.get("ctype", "") and b'name="to[addressLine1]"' in body and b'name="from[addressLine1]"' in body
              and b'name="pdf"' in body and b"%PDF" in body and s.get("idem"), s.get("ctype"))
        check("key never printed", "test_abc" not in out and "test_abc" not in err)
        n = len(SEEN)
        rc, out, err = run(q, base_args, {"POSTGRID_LIVE_API_KEY": "live_abc"} | {}) if False else run(q, base_args + ["--mode", "live", "--agent", "Codex"], {"POSTGRID_LIVE_API_KEY": "live_abc"})
        check("live without --confirm-cost refused (exit 2), nothing sent", rc == 2 and len(SEEN) == n, (rc, err))
        rc, out, err = run(q, base_args + ["--mode", "live", "--agent", "Codex", "--confirm-cost", "1.06"], {"POSTGRID_LIVE_API_KEY": "live_abc"})
        check("live without card on file blocked (exit 3), nothing sent", rc == 3 and len(SEEN) == n and "card on file" in out, (rc, out, err))
        (q / "state").mkdir(exist_ok=True)
        (q / "state" / "postgrid-live-ready.json").write_text(json.dumps({"card_on_file": True}))
        rc, out, err = run(q, base_args + ["--mode", "live", "--agent", "Codex", "--confirm-cost", "1.06", "--json"], {"POSTGRID_LIVE_API_KEY": "live_abc"})
        d = json.loads(out) if out.strip().startswith("{") else {}
        check("live with card marker and confirm-cost creates (mock only)", rc == 0 and d.get("status") == "created" and d.get("estimated_cost_usd") == 1.06, (rc, out, err))
        rc, out, err = run(q, base_args + ["--mode", "live", "--agent", "Codex", "--confirm-cost", "1.06"], {"POSTGRID_LIVE_API_KEY": "live_abc"})
        check("live duplicate refused", rc == 2 and "duplicate" in err, (rc, err))
        rc, out, err = run(q, base_args + ["--mode", "live", "--confirm-cost", "1.06", "--allow-duplicate"], {"POSTGRID_LIVE_API_KEY": "live_abc"})
        check("live with no agent identity refused, nothing sent", rc == 2 and "agent-mailer" in err and len(SEEN) == n + 1, (rc, err))
        n2 = len(SEEN)
        rc, out, err = run(q, base_args + ["--agent", "ViewerBot"], {"POSTGRID_TEST_API_KEY": "test_abc"})
        check("named agent without the role refused even in test mode", rc == 2 and "does not hold" in err and len(SEEN) == n2, (rc, err))
        rc, out, err = run(q, base_args + ["--agent", "Nobody", "--dry-run"])
        check("unregistered agent refused", rc == 2, (rc, err))
        rc, out, err = run(q, base_args + ["--dry-run", "--json"])
        check("unidentified caller may dry run", rc == 0 and json.loads(out)["agent"] == "unidentified", (rc, out, err))
        rc, out, err = run(q, ["--whoami", "--json", "--api-base", base, "--agent", "Codex"], {"POSTGRID_TEST_API_KEY": "test_abc"})
        d = json.loads(out) if out.strip().startswith("{") else {}
        check("whoami: role resolved, test GET returns 200, no letter created", rc == 0 and d.get("pass") and d.get("test_auth_http") == 200 and d.get("created_letter") is False and SEEN[-1].get("method") == "GET", (rc, out, err))
        check("whoami sends an explicit non-default User-Agent (PostGrid edge 403s Python-urllib)", "agent-mailer" in SEEN[-1].get("ua", "") and SEEN[-1]["path"].startswith("/print-mail/v1/contacts"), SEEN[-1])
        check("whoami key never printed", "test_abc" not in out and "test_abc" not in err)
        rc, out, err = run(q, ["--whoami", "--json", "--api-base", base, "--agent", "ViewerBot"], {"POSTGRID_TEST_API_KEY": "test_abc"})
        check("whoami fails for an agent without the role", rc == 1 and json.loads(out)["role"] is None)
        rc, out, err = run(q, ["--whoami", "--json", "--api-base", base, "--agent", "Codex"], {"POSTGRID_TEST_API_KEY": "bad"})
        check("whoami fails on a bad key (401)", rc == 1 and json.loads(out)["test_auth_http"] == 401)
        (q / "secrets").mkdir(); (q / "secrets" / "postgrid.env").write_text("POSTGRID_TEST_KEY=test_file1\nPOSTGRID_LIVE_KEY=live_file1\n")
        rc, out, err = run(q, ["--whoami", "--json", "--api-base", base, "--agent", "Codex"])
        check("keys fall back to the secrets file when LastPass is unavailable", rc == 0 and SEEN[-1]["key"] == "test_file1" and "test_file1" not in out, (rc, out, err))
        rc, out, err = run(q, ["--whoami", "--json", "--api-base", base, "--agent", "Codex"], {"POSTGRID_TEST_API_KEY": "test_env1"})
        check("env override wins over the file", SEEN[-1]["key"] == "test_env1")
        fake = q / "fakelpass"
        fake.write_text("#!/bin/sh\ncase \"$1\" in status) exit 0;; show) printf 'POSTGRID_TEST_KEY=test_lp1\\nPOSTGRID_LIVE_KEY=live_lp1\\n'; exit 0;; add) cat > \"$FAKE_LP_OUT\"; exit 0;; sync) exit 0;; esac\n")
        fake.chmod(0o755)
        rc, out, err = run(q, ["--whoami", "--json", "--api-base", base, "--agent", "Codex"], {"AQ_LPASS": str(fake)})
        check("LastPass is read before the secrets file", rc == 0 and SEEN[-1]["key"] == "test_lp1" and "test_lp1" not in out, (rc, out, err))
        lp_out = q / "lp_captured"
        e = dict(os.environ, AQ_ROOT=str(q), AQ_LPASS=str(fake), FAKE_LP_OUT=str(lp_out))
        p = subprocess.run([sys.executable, str(TOOL.parent / "postgrid_auth.py"), "store-lastpass"], capture_output=True, text=True, env=e)
        check("store-lastpass feeds the file on stdin and prints no key", p.stdout.strip() == "stored" and "POSTGRID_TEST_KEY=test_file1" in lp_out.read_text() and "test_file1" not in p.stdout + p.stderr, (p.stdout, p.stderr))
        e2 = dict(e, AQ_LPASS="/nonexistent/lpass")
        p = subprocess.run([sys.executable, str(TOOL.parent / "postgrid_auth.py"), "store-lastpass"], capture_output=True, text=True, env=e2)
        check("store-lastpass reports pending when lpass is unavailable", p.stdout.startswith("pending"), p.stdout)
        rc, out, err = run(q, base_args + ["--description", "hello \u2014 world", "--dry-run"])
        check("em dash in description refused", rc == 2 and "em dash" in err, (rc, err))
        (q / "bad.pdf").write_text("not a pdf")
        rc, out, err = run(q, ["--pdf", str(q / "bad.pdf")] + to)
        check("non-PDF refused", rc == 2, (rc, err))
        rc, out, err = run(q, ["--pdf", str(pdf), "--to-name", "Jane"])
        check("incomplete recipient refused", rc == 2, (rc, err))
        check("ledger written", (q / "state" / "postgrid-letters.jsonl").exists())
    srv.shutdown()
    print("send_letter test", "FAIL: " + ", ".join(bad) if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
