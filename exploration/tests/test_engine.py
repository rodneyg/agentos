import tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from exploration.budget import BudgetError, reserve_slot
from exploration.debate import run_debate
from exploration.hardware import should_pause
from exploration.hunters import ecosystem, methods, network, procurement
from exploration.isolation import assert_write_path, IsolationError
from exploration.ledger import Ledger, LedgerError
from exploration.promotion import qualifies
from exploration.safety import GateSet, REQUIRED_GATES, stage_bet, stage_draft
from core.approvals import ApprovalLedger

GOOD={"load_1m":5.0,"memory_pressure":"normal","apfs_usable_bytes":60*1024**3,"swap_free_mb":2048}


class EngineTests(unittest.TestCase):
    def test_one_exploration_slot_and_core_reservation(self):
        with tempfile.TemporaryDirectory() as td:
            with reserve_slot(Path(td),probe=(lambda: GOOD),active_core_slots=2,total_slots=3):
                with self.assertRaises(BudgetError): reserve_slot(Path(td),probe=(lambda: GOOD),active_core_slots=2,total_slots=3)
            with self.assertRaises(BudgetError): reserve_slot(Path(td),probe=(lambda: GOOD),active_core_slots=1,total_slots=3)
            with self.assertRaises(BudgetError): reserve_slot(Path(td),probe=(lambda: GOOD),active_core_slots=2,total_slots=4)
    def test_quota_and_zero_grok(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(BudgetError): reserve_slot(Path(td),probe=(lambda: GOOD),active_core_slots=2,quota_fraction=.21)
            with self.assertRaises(BudgetError): reserve_slot(Path(td),probe=(lambda: GOOD),active_core_slots=2,grok_chat_turns=1)
    def test_hardware_yields_on_each_threshold_and_unknown(self):
        good={"load_1m":9.99,"memory_pressure":"normal","apfs_usable_bytes":42*1024**3,"swap_free_mb":1024}
        self.assertFalse(should_pause(lambda:good)[0])
        for key,value in (("load_1m",10.0),("memory_pressure","warn"),("apfs_usable_bytes",42*1024**3-1)):
            m=dict(good);m[key]=value;self.assertTrue(should_pause(lambda:m)[0])
        self.assertTrue(should_pause(lambda: (_ for _ in ()).throw(OSError()))[0])
        self.assertTrue(should_pause(lambda:{"load_1m":1})[0])
    def test_write_boundary(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/"exploration";root.mkdir()
            self.assertEqual(assert_write_path(root/"ledger.json",root),(root/"ledger.json").resolve())
            with self.assertRaises(IsolationError):assert_write_path(Path(td)/"core/config.json",root)
    def test_gates_fail_closed_and_generic_mailboxes_rejected(self):
        self.assertTrue(GateSet({}).check({"to":"person@company.test"}))
        gates=GateSet({g:(lambda item:True) for g in REQUIRED_GATES})
        self.assertTrue(any("generic" in r for r in gates.check({"to":"support@company.test"})))
        gates.checks["thread_cooldown_72h"]=lambda item:False
        self.assertTrue(any("thread_cooldown" in r for r in gates.check({"to":"person@company.test"})))
    def test_approval_staging_requires_all_shared_gates(self):
        with tempfile.TemporaryDirectory() as td:
            ledger=ApprovalLedger(Path(td)/"exploration")
            item={"channel":"email","to":"person@example.test","subject":"Draft","body":"Draft only"}
            with self.assertRaises(ValueError):stage_draft(ledger,GateSet({}),"T",item)
            gates=GateSet({g:(lambda _:True) for g in REQUIRED_GATES})
            staged=stage_draft(ledger,gates,"T",item)
            self.assertEqual(ledger.status(staged["id"]),"pending")
            from types import SimpleNamespace
            with self.assertRaises(ValueError):stage_bet(ledger,gates,"T",item,SimpleNamespace(passed=False))
            approved_bet=stage_bet(ledger,gates,"T",item,SimpleNamespace(passed=True))
            self.assertEqual(approved_bet["item"]["status"],"draft")
    def test_promotion_thresholds(self):
        self.assertFalse(qualifies({"verification_rate":.376}))
        self.assertTrue(qualifies({"verification_rate":.377}))
        self.assertTrue(qualifies({"cpu_ram_lower":True}))
        self.assertTrue(qualifies({"grok_burn_lower":True}))
        self.assertFalse(qualifies({}))
    def test_procurement_rules(self):
        now=datetime(2026,12,8,tzinfo=timezone.utc)
        base={"status":"open","posted_at":(now-timedelta(days=3)).isoformat(),"title":"AI agents in Python","remote":True}
        self.assertTrue(procurement.eligible(base,now=now)[0])
        cases=[dict(base,status="closed"),dict(base,posted_at=(now-timedelta(days=15)).isoformat()),
               dict(base,title="WordPress-only rebuild"),dict(base,title="Python",municipal=True,requires_sam_uei=True),
               dict(base,title="AI engineering",municipal=True,notarized_within_48h=True),
               dict(base,title="Python",requirements="subcontractors prohibited"),
               dict(base,title="React Native",remote=False)]
        for item in cases:self.assertFalse(procurement.eligible(item,now=now)[0],item)
        calls=[]
        result=procurement.scan(lambda url:(calls.append(url) or [base]),{"Austin":"https://fixture.test"},now=now)
        self.assertEqual(len(result),1);self.assertEqual(calls,["https://fixture.test"])
        self.assertEqual(result[0]["status"],"draft")
    def test_other_hunters_use_injected_fetcher_and_public_proof(self):
        fixture=lambda url:{"items":[{"state":"open","proof_url":"https://github.test/1","reproducible":True}]}
        self.assertEqual(len(ecosystem.scan(fixture,["https://api.test"])),1)
        n=network.scan(lambda url:[{"trigger":"hiring","proof_url":"https://public.test","public":True}],{"Solid":"https://feed.test"})
        self.assertEqual(len(n),1)
        out=methods.scan(lambda url:{"verified":True,"reputable":True,"source_url":url},["https://method.test"],lambda item:(1.0,1.2))
        self.assertAlmostEqual(out[0]["benchmark"]["diff"],.2)
    def test_debate_pass_and_each_drop(self):
        def b(_):return {"artifact":"working demo"}
        def s(*_):return {"value":3,"effort":1,"delay":1}
        def c(*_):return {"proof_verified":True,"no_core_conflict":True,"constraints":{k:True for k in ("financial","legal","technical","reputation")}}
        signal={"proof":"https://source.test"}
        self.assertTrue(run_debate(signal,builder=b,strategist=s,critic=c).passed)
        self.assertFalse(run_debate({},builder=b,strategist=s,critic=c).passed)
        self.assertFalse(run_debate(signal,builder=lambda _: {},strategist=s,critic=c).passed)
        self.assertFalse(run_debate(signal,builder=b,strategist=lambda *_:{"value":4,"effort":1,"delay":1},critic=c).passed)
        self.assertFalse(run_debate(signal,builder=b,strategist=s,critic=lambda *_:{"proof_verified":True,"no_core_conflict":False,"constraints":{}}).passed)
        for key in ("financial","legal","technical","reputation"):
            failed={k:True for k in ("financial","legal","technical","reputation")}; failed[key]=False
            result=run_debate(signal,builder=b,strategist=s,critic=lambda *_, f=failed:{"proof_verified":True,"no_core_conflict":True,"constraints":f})
            self.assertFalse(result.passed,key)
        self.assertFalse(run_debate(signal,builder=b,strategist=s,critic=lambda *_:{"proof_verified":False,"no_core_conflict":True,"constraints":{k:True for k in ("financial","legal","technical","reputation")}}).passed)
    def test_ledger_week_cap_and_fourteen_day_close(self):
        with tempfile.TemporaryDirectory() as td:
            ledger=Ledger(Path(td)/"exploration")
            now=datetime(2026,12,7,12,tzinfo=timezone.utc)
            ledger.add_bet({"id":"a"},now=now);ledger.add_bet({"id":"b"},now=now)
            with self.assertRaises(LedgerError):ledger.add_bet({"id":"c"},now=now)
            old=now-timedelta(days=14)
            ledger._mutate(lambda d: d["bets"][0].update(created_at=old.isoformat()))
            ledger._mutate(lambda d:d["bets"][1].update(created_at=old.isoformat(),proof=[{"kind":"reply"}]))
            closed=ledger.close_stale(now=now)
            self.assertEqual([b["id"] for b in closed],["a"])
            state=__import__('json').loads((Path(td)/"exploration"/"ledger.json").read_text())
            self.assertEqual([b["status"] for b in state["bets"]],["closed","active"])

    def test_exploration_slot_refused_when_load_or_swap_is_bad(self):
        with tempfile.TemporaryDirectory() as td:
            for bad in ({"load_1m":10.0},{"load_1m":12.5},{"swap_free_mb":1023},{"swap_free_mb":0}):
                m=dict(GOOD); m.update(bad)
                with self.assertRaises(BudgetError):
                    reserve_slot(Path(td),active_core_slots=2,total_slots=3,probe=lambda:m)
            m=dict(GOOD); del m["swap_free_mb"]
            with self.assertRaises(BudgetError):
                reserve_slot(Path(td),active_core_slots=2,total_slots=3,probe=lambda:m)
            with reserve_slot(Path(td),active_core_slots=2,total_slots=3,probe=lambda:GOOD):
                pass

if __name__=="__main__":unittest.main()
