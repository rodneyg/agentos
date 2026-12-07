import importlib.util, json, os, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2] if Path(__file__).parent.name=="prepared" else Path(__file__).resolve().parents[1]
MODULE=Path(__file__).with_name("constraints.py") if Path(__file__).parent.name=="prepared" else ROOT/"tools"/"constraints.py"
spec=importlib.util.spec_from_file_location("constraints",MODULE)
constraints=importlib.util.module_from_spec(spec); spec.loader.exec_module(constraints)
class ConstraintTests(unittest.TestCase):
 def q(self):
  d=tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup); q=Path(d.name); (q/"state").mkdir(); return q
 def test_real_historical_event_normalization(self):
  lines=["2026-11-26 18:21:04 ET\tclaude\tstop\tT-99484123229955938-supply-decline-vouch\tSession limit reached after 5h", "2026-11-26 18:22:04 ET\tclaude\tstop\tT-994841232297670-supply-decline-vouch\tSession limit reached after 5h"]
  self.assertEqual(constraints._norm(lines[0].split("\t")[-1]),constraints._norm(lines[1].split("\t")[-1]))
  self.assertEqual(constraints._norm("failed /Users/exampleowner/agent-queue/T-1234567890-build-thing at 2026-11-26 18:20:00 ET code 503"),"failed <path> at code")
  self.assertEqual(constraints._classify("claude 5 hour session usage 97 is at or above the stop line"),"external")
 def test_consolidates_counts_and_preserves_first_seen(self):
  q=self.q(); p=q/"state"/"postmortems.jsonl"; p.write_text("\n".join(json.dumps({"status":"open","symptom":x}) for x in ["claude session limit reached task T-123456789-supply", "claude session limit reached task T-999999999-supply"]))
  a=constraints.snapshot(q,now=100,persist=True); b=constraints.snapshot(q,now=200,persist=True); self.assertEqual(len(b["constraints"]),1); self.assertEqual(b["constraints"][0]["first_seen"],100); self.assertEqual(b["constraints"][0]["occurrences"],2); self.assertTrue((q/"state"/"constraints"/"history.jsonl").exists())
 def test_event_rows_keep_affected_task_ids(self):
  q=self.q(); (q/"events.log").write_text("2026-11-26 18:21:04 ET\tT-12345-real-task\tdispatch-claude-quota-deferred\tClaude session usage above stop line\n")
  r=constraints.snapshot(q,now=100,persist=False); x=next(x for x in r["constraints"] if "session usage above stop line" in x["key"]); self.assertEqual(x["affected_tasks"],["T-12345-real-task"]); self.assertEqual(x["blocked_tasks_measured"],1); self.assertGreater(x["first_seen"],0)
 def test_attempts_escalations_decisions_and_breakers_are_scanned(self):
  q=self.q(); (q/"dispatch").mkdir(); (q/"state"/"operating-loop").mkdir(parents=True)
  (q/"dispatch"/"attempts.tsv").write_text("task\t1\t2\t3\t4\t5\t6\t7\tfailed\tverify failed\tVERIFY returned 1\n")
  (q/"state"/"operating-loop"/"decisions.jsonl").write_text(json.dumps({"status":"blocked","task":"T-12345-task","situation":"blocked waiting for credential"})+"\n")
  (q/"needs-rodney.tsv").write_text("task\tstatus\nT-12345-task\topen\n")
  (q/"dispatch"/"breaker.json").write_text(json.dumps({"agy":{"state":"open","trips":2}}))
  groups=constraints._historical(q)
  self.assertTrue(any("verify returned" in key or "verify failed" in key for key in groups))
  self.assertTrue(any(x["classification"]=="human_step" for x in groups.values()))
  self.assertTrue(any("agy dispatch breaker" in key for key in groups))
  self.assertTrue(any("blocked waiting for credential" in key for key in groups))
 def test_resolved_needs_rodney_rows_do_not_count_as_open_human_steps(self):
  q=self.q(); (q/"needs-rodney.tsv").write_text("task\tstatus\nT-123456-one\topen\nT-123457-two\tpending\nT-123458-three\ttracked in T-999\nT-123459-four\tresolved 2026-11-26 by CoS\nT-123460-five\texpired 2026-11-25\n")
  groups=constraints._historical(q); x=groups[constraints._norm("open human escalation needs Rodney")]
  self.assertEqual(x["occurrences"],3); self.assertEqual(x["classification"],"human_step"); self.assertEqual(len(x["affected_tasks"]),3)
 def test_needs_rodney_counts_follow_current_open_rows(self):
  q=self.q(); path=q/"needs-rodney.tsv"
  path.write_text("task\tstatus\nT-123456-one\topen\nT-123457-two\tpending\nT-123458-three\ttracked in T-999\nT-123459-four\tresolved 2026-11-26 by CoS\n")
  first=constraints.snapshot(q,now=100,persist=True); x=next(x for x in first["human_steps"] if x["key"]==constraints._norm("open human escalation needs Rodney"))
  self.assertEqual(x["occurrences"],3); self.assertEqual(x["blocked_tasks_measured"],3); self.assertEqual(x["human_escalations_measured"],3)
  path.write_text("task\tstatus\nT-123459-four\tresolved 2026-11-26 by CoS\n")
  second=constraints.snapshot(q,now=200,persist=True)
  self.assertFalse(any(x["key"]==constraints._norm("open human escalation needs Rodney") for x in second["human_steps"]))
 def test_cpu_staging_cap_is_separate_from_unlaunchable_gap(self):
  q=self.q(); r=constraints._launchability(q,{"queue":{"eligible":0},"capacity":{"eligible_ready":4,"cpu_saturated":True,"free":0}})
  self.assertEqual(r["unlaunchable_count_estimated"],0); self.assertEqual(r["capacity_blocked_eligible_measured"],4); self.assertEqual(r["reasons"]["other_dispatch_eligibility"],0)
 def test_all_screen_and_browser_pause_flags_are_counted(self):
  q=self.q(); (q/"state"/"screen").mkdir(parents=True); (q/"state"/"browser").mkdir(parents=True)
  (q/"state"/"screen"/"PAUSED").touch(); (q/"browser-parallel.lock").touch()
  r=constraints.snapshot(q,now=100,persist=False)
  self.assertTrue(any(x["name"]=="paused screen browser queue" and x["occurrences"]==2 for x in r["constraints"]))
 def test_launchability_reasons_and_gap(self):
  q=self.q(); ready=q/"ready"; ready.mkdir(); p=ready/"T-123456-test"; p.mkdir(); (p/"HOLD").write_text("hold")
  r=constraints._launchability(q,{"queue":{"eligible":2},"capacity":{"eligible_ready":1,"cpu_saturated":True,"free":0}}); self.assertEqual(r["reasons"]["held_lane_or_hold_file"],1); self.assertEqual(r["reasons"]["other_dispatch_eligibility"],0); self.assertEqual(r["obs_dispatch_delta"],1); self.assertEqual(r["gap_reason_overflow"],1); self.assertEqual(r["capacity_blocked_eligible_measured"],1)
  c=q/"dispatch"/"claimed"; c.mkdir(parents=True); (c/"T-987654").touch(); t=ready/"T-987654-other"; t.mkdir(); r=constraints._launchability(q,{"queue":{"eligible":0},"capacity":{"eligible_ready":0,"free":0}}); self.assertEqual(r["reasons"]["claimed"],1)
 def test_launchability_names_pacing_and_lane_reasons(self):
  q=self.q(); ready=q/"ready"; ready.mkdir()
  p=ready/"T-123456-future"; p.mkdir(); (p/"TASK.md").write_text("ticket"); (p/"VERIFY.sh").write_text("exit 0"); (p/"LANE").write_text("headless\n"); (p/"APPROVED").write_text("Approved by: Rodney\nApproved at: 2026-11-20 18:00\nBoard row: T-123456\n"); (p/"NOT_BEFORE").write_text("2099-01-01 00:00\n")
  u=ready/"T-654321-unknown"; u.mkdir(); (u/"TASK.md").write_text("ticket"); (u/"VERIFY.sh").write_text("exit 0"); (u/"LANE").write_text("instinct-handoff\n"); (u/"APPROVED").write_text("Approved by: Rodney\nApproved at: 2026-11-20 18:00\nBoard row: T-654321\n")
  r=constraints._launchability(q,{"queue":{"eligible":0},"capacity":{"eligible_ready":0,"free":1}})
  self.assertEqual(r["reasons"]["not_before"],1); self.assertEqual(r["reasons"]["unsupported_lane"],1); self.assertEqual(r["reasons"]["other_dispatch_eligibility"],0)
 def test_off_switch(self):
  q=self.q(); (q/"state"/"constraints").mkdir(); (q/"state"/"constraints"/"OFF").touch(); self.assertTrue(constraints.snapshot(q,now=100)["disabled"])
 def test_metrics_classification_ranking_and_estimates(self):
  q=self.q(); (q/"state"/"postmortems.jsonl").write_text(json.dumps({"status":"open","symptom":"retry parser failed with malformed response"})+"\n")
  r=constraints.snapshot(q,now=100,persist=True); x=r["constraints"][0]; self.assertEqual(x["classification"],"fixable_code"); self.assertIn("rank_score",x); self.assertIn("blocked_task_hours_estimated",x); self.assertIsNone(x["blocked_task_hours_measured"]); m=json.loads((q/"state"/"constraints"/"metrics.json").read_text()); self.assertEqual(m["new_constraints_revealed"],0); self.assertEqual(m["recurrences_prevented"],0)
 def test_fix_task_created_with_safety_contract_and_single_open_cap(self):
  q=self.q(); x={"key":"parser failed","name":"parser failed","classification":"fixable_code","symptoms":["historical failure"],"occurrences":2,"blocked_tasks_measured":1}; data={"launchability":{"reasons":{},"capacity_free":1},"fix_history":[]}; (q/"dispatch").mkdir(); (q/"dispatch"/"launched.tsv").write_text("".join(f"k{i}\tfolder\t{100+i}\n" for i in range(10)))
  folder=constraints._create_fix(q,x,1000,data,{"capacity_share_24h":.1}); self.assertIsNotNone(folder); p=q/folder; task=(p/"TASK.md").read_text(); self.assertIn("safe_change.sh",task); self.assertIn("never raise spend caps",task); self.assertIn("historical failures",task.lower()); evidence=json.loads((p/"evidence"/"historical-failures.json").read_text()); self.assertEqual(evidence["symptoms"],["historical failure"]); self.assertIsNone(constraints._create_fix(q,x,1001,data,{"capacity_share_24h":.1}))
  self.assertIsNone(constraints._create_fix(q,x,1002,dict(data,value_lanes_starved=True),{"capacity_share_24h":.1}))
 def test_generated_verify_runs_from_the_task_folder(self):
  q=self.q(); x={"key":"parser failed","name":"parser failed","classification":"fixable_code","symptoms":["historical failure"],"occurrences":2}; data={"launchability":{"reasons":{},"capacity_free":1},"fix_history":[]}; (q/"dispatch").mkdir(); (q/"dispatch"/"launched.tsv").write_text("".join(f"k{i}\tfolder\t{100+i}\n" for i in range(10)))
  p=q/constraints._create_fix(q,x,1000,data,{"capacity_share_24h":.1}); (q/"tests").mkdir()
  for body,ok in (("self.assertTrue(True)",True),("self.assertTrue(False)",False)):
   (q/"tests"/"test_constraints.py").write_text("import unittest\nclass T(unittest.TestCase):\n def test_queue_copy(self): "+body+"\n")
   r=subprocess.run(["sh",str(p/"VERIFY.sh")],cwd=p,env=dict(os.environ,AGENT_QUEUE=str(q),PYTHONDONTWRITEBYTECODE="1"),capture_output=True,text=True)
   self.assertEqual(r.returncode==0,ok,r.stderr)
 def test_fix_queue_does_not_starve_a_value_lane(self):
  q=self.q(); (q/"state"/"postmortems.jsonl").write_text(json.dumps({"status":"open","symptom":"parser failed"})+"\n")
  (q/"ready").mkdir(); (q/"ready"/"T-123456-value").mkdir(); (q/"ready"/"T-123456-value"/"VALUE").write_text("A\n")
  (q/"dispatch").mkdir(); (q/"dispatch"/"launched.tsv").write_text("".join(f"k{i}\tfolder\t{100+i}\n" for i in range(10)))
  r=constraints.snapshot(q,now=1000,obs={"capacity":{"free":1,"eligible_ready":0},"queue":{"eligible":0}},persist=False)
  self.assertEqual(r["open_fixes"],[])
 def test_refuses_identical_failed_hypothesis(self):
  q=self.q(); x={"key":"parser failed","name":"parser failed","classification":"fixable_code","symptoms":[],"occurrences":1}; data={"launchability":{"reasons":{},"capacity_free":1},"fix_history":[{"hypothesis":"smallest permanent fix for parser failed","result":"not_reduced"}]}; (q/"dispatch").mkdir(); (q/"dispatch"/"launched.tsv").write_text("".join(f"k{i}\tfolder\t{100+i}\n" for i in range(10))); self.assertIsNone(constraints._create_fix(q,x,1000,data,{"capacity_share_24h":.1}))
 def test_open_fix_cap_counts_lane_runtime_folders(self):
  q=self.q(); p=q/"headless"/"T-123456-open-constraint-fix"; p.mkdir(parents=True); (p/"TASK.md").write_text("Constraint fix: parser")
  self.assertEqual(constraints._open_fixes(q),[p])
 def test_equal_window_metrics_and_result_lifecycle(self):
  q=self.q(); (q/"events.log").write_text("100\tactor\tblocked\tparser failed\n200\tactor\tfailed\tparser failed\n300\tactor\tok\tparser fixed\n")
  key=constraints._norm("parser failed"); m=constraints._window_metrics(q,key,50,250); self.assertEqual(m["occurrences"],2); self.assertEqual(m["blocked_tasks"],2)
  fix={"task":"ready/T-1-fix","constraint_key":key,"started":100,"window_seconds":100,"result":"queued"}; (q/"ready"/"T-1-fix").mkdir(parents=True); (q/"ready"/"T-1-fix"/"RESULT.md").write_text("STATUS: SUCCESS\n")
  constraints._advance_fix_history(q,[fix],300); self.assertEqual(fix["result"],"implemented"); constraints._advance_fix_history(q,[fix],400); self.assertEqual(fix["result"],"not_reduced"); self.assertEqual(fix["verification_windows"]["after_end"],400)
 def test_reclassifying_queued_external_fix_holds_it(self):
  q=self.q(); p=q/"ready"/"T-1-bad-fix"; p.mkdir(parents=True); (p/"TASK.md").write_text("Constraint fix: session quota")
  h=[{"task":"ready/T-1-bad-fix","constraint_key":"claude quota","result":"queued"}]; constraints._reconcile_fix_classification(q,h,[{"key":"claude quota","classification":"external"}]); self.assertTrue((p/"HOLD").exists()); self.assertEqual(h[0]["result"],"refused_classification"); self.assertEqual(constraints._open_fixes(q),[])
 def test_quota_is_external_and_cpu_observed(self):
  q=self.q(); (q/"GEMINI_QUOTA.txt").write_text("held"); r=constraints.snapshot(q,now=100,obs={"capacity":{"cpu_saturated":True,"load1":62,"cpus":12},"queue":{}},persist=False); self.assertTrue(any(x["classification"]=="external" for x in r["constraints"])); self.assertIn("cpu saturation",{x["name"] for x in r["constraints"]})
 def test_soaking_postmortem_is_not_an_open_constraint(self):
  q=self.q(); s="replies from Person-10, Person-09 and Person-53 never appeared in email-reply-sla.tsv; quiet warm intros (Person-61) untracked"
  row={"id":"PM-1","status":"fixed_pending_soak","symptom":s,"soak_until":"2026-12-03T13:45:00-05:00"}; end=constraints._epoch(row["soak_until"])
  (q/"state"/"postmortems.jsonl").write_text("\n".join(json.dumps(row) for _ in range(90))+"\n")
  key=constraints._norm(s); seen=lambda now: {x["key"]:x["occurrences"] for x in constraints.snapshot(q,now=now,persist=False)["constraints"]}
  self.assertNotIn(key,seen(end-60))
  self.assertEqual(seen(end+60)[key],1)
  (q/"state"/"postmortems.jsonl").write_text(json.dumps(dict(row,soak_until=""))+"\n")
  self.assertIn(key,seen(end-60))
 def test_reopened_postmortem_counts_and_resolved_version_wins(self):
  q=self.q(); p=q/"state"/"postmortems.jsonl"; a={"id":"PM-2","symptom":"parser dropped a reply"}
  key=constraints._norm(a["symptom"]); seen=lambda: {x["key"]:x["occurrences"] for x in constraints.snapshot(q,now=100,persist=False)["constraints"]}; soak=dict(a,status="fixed_pending_soak",soak_until="2099-01-01T00:00:00-05:00")
  p.write_text("\n".join(json.dumps(x) for x in (soak,dict(a,status="open")))+"\n")
  self.assertEqual(seen()[key],1)
  p.write_text("\n".join(json.dumps(x) for x in (dict(a,status="open"),dict(a,status="resolved")))+"\n")
  self.assertNotIn(key,seen())
if __name__=="__main__": unittest.main()
