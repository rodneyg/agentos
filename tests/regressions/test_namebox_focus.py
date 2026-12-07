"""t1157u: Google sync failed with '#t-name-box' click timeout (45s). focusNameBox must fall back
from click -> forced click -> DOM focus, reload once, and fail fast with a clear error."""
import json, subprocess, textwrap, unittest
from pathlib import Path
W = Path(__file__).resolve().parents[2] / "tools" / "sheets_code_writer.mjs"

def run(js):
    code = f"import {{ focusNameBox }} from '{W}';\n" + textwrap.dedent(js)
    r = subprocess.run(["node", "--input-type=module", "-e", code, "--", "--lib"], capture_output=True, text=True, timeout=120)
    return r.returncode, (r.stdout + r.stderr).strip()

PAGE = """
const mk = (clickFails, domFocus) => { const calls=[];
  const box = { click: async (o={}) => { calls.push(o.force?'force':'click'); if (clickFails(o)) throw new Error('Timeout'); } };
  const page = { keyboard:{press:async()=>{}}, evaluate: async()=>domFocus, reload: async()=>{calls.push('reload')},
    waitForSelector: async()=>{}, waitForTimeout: async()=>{}, screenshot: async()=>{calls.push('shot')} };
  return {box,page,calls}; };
"""
class T(unittest.TestCase):
    def test_plain_click_ok(self):
        rc,out=run(PAGE+"const {box,page,calls}=mk(()=>false,false); await focusNameBox(page,box,{shots:'/tmp'}); console.log(JSON.stringify(calls));")
        self.assertEqual(rc,0,out); self.assertEqual(json.loads(out.splitlines()[-1]),["click"])
    def test_force_click_fallback(self):
        rc,out=run(PAGE+"const {box,page,calls}=mk(o=>!o.force,false); await focusNameBox(page,box,{shots:'/tmp'}); console.log(JSON.stringify(calls));")
        self.assertEqual(rc,0,out); self.assertEqual(json.loads(out.splitlines()[-1]),["click","force"])
    def test_dom_focus_fallback(self):
        rc,out=run(PAGE+"const {box,page,calls}=mk(()=>true,true); await focusNameBox(page,box,{shots:'/tmp'}); console.log(JSON.stringify(calls));")
        self.assertEqual(rc,0,out)
    def test_total_failure_reloads_and_raises(self):
        rc,out=run(PAGE+"const {box,page,calls}=mk(()=>true,false); try { await focusNameBox(page,box,{shots:'/tmp/p7shots'}); } catch(e){ console.log('ERR '+e.message+' '+calls.includes('reload')); }")
        self.assertIn("ERR name-box not interactive after 3 attempts true", out)
if __name__ == "__main__": unittest.main()

class ValueTierJobsDaily(unittest.TestCase):
    def test_jobs_daily_is_conversion(self):
        import sys; sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        import value_tier
        self.assertEqual(value_tier.tier(Path("/x/T-12339-jobs-daily-1123")), "B")

class BudgetGateUsesTier(unittest.TestCase):
    def test_tier_b_allowed_at_60pct(self):
        import sys, tempfile, time
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        import codex_quota, value_tier
        q = Path(tempfile.mkdtemp()); (q / "state").mkdir()
        (q / "state" / "CODEX_DAILY_BUDGET").write_text("10\n")
        for i in range(7): codex_quota.record_launch(q, f"T-{i}", 2)
        base = value_tier.base_rank(Path("/x/T-12339-jobs-daily-1123"))
        self.assertEqual(base, 1)
        self.assertTrue(codex_quota.budget_allows(q, base)[0])
        self.assertFalse(codex_quota.budget_allows(q, 1.485)[0])  # the old EV-adjusted rank was wrongly held

class TopupIsMaintenance(unittest.TestCase):
    def test_topup_filler_is_tier_d_even_for_screenhawk(self):
        import sys; sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        import value_tier
        self.assertEqual(value_tier.tier(Path("/x/T-12209-topup-wire-screenhawk-pr-24-store-draft-tests")), "D")
        self.assertEqual(value_tier.tier(Path("/x/T-12339-jobs-daily-1123")), "B")
