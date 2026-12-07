# Linear mirror of the Agent Task Board (Dec 4, 2026)

## Purpose
Linear holds a read-only mirror of the Agent Task Board so Rodney can triage and track work in Linear without the Board stopping being the source of truth.

## Alignment
This follows the standing rule that the Board stays authoritative (rules/TASK_BOARD_SYNC_RULE.md and Rodney's Dec 4 instruction that Linear is a mirror until he says otherwise). Nothing on the Board is deleted or edited. No new Linear API key is created; spend and credential boundaries stay intact.

## Problem
The Board has 13,922 rows (not the 6,598 in the original brief). The Linear connector creates one issue per call and cannot add teams or workflow states, so a full chat import is too slow, and Failed, Blocked, Deferred and Waiting on Rodney would collapse unless they are kept some other way.

## Before
Mapping, labels and projects were in place by 7:44 PM ET, and 149 coverage rows (a status-and-label pilot plus titled In Progress, In Review and waiting-on-Rodney work) were imported through the connector and audited at 100% of those rows at 7:57 PM ET. 13,772 rows were still missing. A stub doc had treated the migration as not started.

## Now
An official-format Linear CSV of the remaining titled, non-Done rows is at state/linear_migration/linear_import_active.csv (2,438 issues) plus a 20-row trial file. 10,529 Done or Verified rows stay on the Board only. 824 untitled placeholder rows are skipped and counted below. 149 rows already mirrored are excluded so a rerun cannot duplicate them. The 20-row trial import through signed-in Chrome has not started: Rodney was using the Mini (desktop_guard active) at 8:02 PM ET, and the screen job is waiting for idle.

## Reasoning
Stamped 8:05 PM ET, Friday, Dec 4, 2026. Chief of Staff chose Linear's official CSV importer in the Mini's signed-in Chrome, not a new personal API key (that would be a new credential, which needs approval) and not 13,000 more connector calls (too slow and noisy). Only titled, non-Done rows are imported so Linear is not flooded with 10,529 completed tickets; that history stays on the Board, and each Linear project description links to it. If the in-product Import/Export page is only the CLI importer, which needs a personal API key, this work stops and reports that rather than creating a key.

Status: PARTIAL. 149 of 13,922 Board rows are mirrored and audited (100% of the mirrored rows match). 2,438 titled active rows are ready to import. The Board was only read, never written.

## Source of truth
- The Agent Task Board Sheet (EXAMPLE_DOC_ID_08, tab Tasks, gid 1998753471) stays the
  source of truth until Rodney says otherwise. Linear is a read-only MIRROR. Every mirror issue says so in a note
  at the top. Edit the Board, never the mirror issue.
- The migration never writes the Board. It reads a Board export made by the read-only
  tools/sheets_export_tasks_csv.mjs. Records behind the Board are defined in rules/TASK_BOARD_SYNC_RULE.md and
  rules/BOARD_STATUS_MAPPING.md (Board integrity worker, Dec 4).
- Workspace: Income Lab (https://linear.app/incomelab), Basic plan (paid Dec 4).
- Delegation: D-0069, linked to learning log L-0028. Decision: state/decision_log.tsv, 8:00 PM ET Dec 4.

## Teams
- Linear has one team today: Income Lab (key SAF). The Linear connector has no create-team tool, so no team was
  created. Finer grouping uses projects (below) and labels. Proposed 5-team split for when Rodney creates teams in
  Linear settings (Basic allows 5): Income Lab (income, revenue, distribution), Products (SafeDose, Vouch,
  Phantom, ScreenHawk, TempleToss, SeenClearly, side products), Jobs, Agent OS (operations, system, agent ops),
  Personal. Moving a project to a new team carries its issues.

## Projects (Board Product/Area -> Linear project; raw Area kept in each description)
- SafeDose: SafeDose, SafeDose landing page, Safe, SafeAPI, SAFE Easy Privacy
- Vouch: Vouch. Phantom: Phantom, Phantom Audio Lab, Phantom + Omi. Job Search: Jobs
- Agent Ops: Operations, System, Agent Ops, Ops, Agent system, Mini ops, Security, Control, GitHub
- Income Experiments: Income, Revenue, Experiments, Revenue Ops
- Next income tests: Distribution, Launch, Outreach, Follow-on, Investors, Relationships, Consulting, Opportunities
- New projects created Dec 4: ScreenHawk (P-SAF-11), TempleToss (P-SAF-12), SeenClearly (P-SAF-13),
  Other products (Board mirror) (P-SAF-14) for the long tail. Blank Area (4,906 rows) gets no project.
- Done history is not imported. Each of these project descriptions links to the Board Tasks tab.

## Status mapping (consistent with rules/BOARD_STATUS_MAPPING.md rule 6)
Linear workflow states cannot be added through the connector, so the Board states Linear lacks are kept with a
single-select label group "Board status". State type plus label always round-trips to the Board word.

| Board Status | Linear state | Board status label |
|---|---|---|
| Done, Verified | Done | |
| Canceled | Canceled | |
| Failed, "Failed: ...", Verify failed | Canceled | Board: Failed |
| Blocked, Needs attention | Todo | Board: Blocked |
| waiting on Rodney | Todo | Board: Waiting on Rodney |
| Parked, Hold, Scheduled, Pending, Skipped, Deferred | Backlog | Board: Deferred |
| Backlog | Backlog | |
| Todo, Ready | Todo | |
| In Progress | In Progress | |
| In Review, Review, PR opened (not merged) | In Review | |
| blank, Empty, No change, or an Area/Agent word typed in Status | Todo | Board: No status |

So Failed (Canceled + Board: Failed) is never confused with a real cancel, Blocked and Deferred never look like
plain Todo or Backlog, and Done stays Done. The raw Board word is also written in every description.
If Rodney later adds custom Linear states (Failed, Blocked), relabel by filter; the labels make that one query.

## Priority, assignee, due date
- Priority: High 2, Medium 3, Low 4, Urgent 1. Blank and non-priority text (A, "run of recurring T-668") -> 0
  (No priority); the raw value is in the description. Only 94 Board rows have any priority.
- Assignee: Linear has one human user (Rodney). Agent is kept as a label in the existing Agent group:
  Codex, Claude, Gemini, Chief of Staff, Instinct, Launch Lead, Local model, Other. Board Agent "Rodney"
  becomes the Linear assignee Example Owner. Raw Agent is in the description.
- Due date: the Board has no due date column. Mirror issues carry no due date, and the audit checks that.

## Official Linear CSV format (checked Dec 4 against linear.app/docs/cli-importer and LinearCsvImporter.ts)
Columns written: Title, Description, Status, Priority (No priority, Urgent, High, Medium, Low), Assignee
(full name), Labels (joined with comma space, which is what the importer splits on), Project, Due Date,
Created, Started, Completed, Archived (blank). The importer today uses Title, Description, Priority, Status,
Assignee, Labels, Created, Completed, Started, Estimate. Project and Due Date are in the export template but
are not imported; the description still names the Board project, and projects themselves are already in Linear.
Idempotency: Title prefix "[<Board ID>] " plus the "Board mirror" label. Description ends with "Board-ID: <id>".
Board rows whose Linear ID column holds a native SAF issue (T-22005 -> SAF-161) are not in the CSV.

## Counts (Board export 7:56 PM ET Dec 4, plan plus checkpoint)
- Board rows: 13,922
- Already mirrored and audited: 149 (100% pass on those rows; 1 documented native-issue exception, T-22005/SAF-161)
- Done or Verified, left on the Board: 10,529
- Untitled placeholders, skipped (not Done): 824 (Blocked 544, In Progress 104, No status 102, Failed 31, Deferred 24, Todo 12, In Review 7)
- Native existing Linear issue, linked not copied: 1
- Remaining to import (titled, not Done, not already mirrored): 2,438
  (Blocked 1,093, Todo 890, Failed 292, Deferred 107, No status 32, Backlog 24)
- Files: state/linear_migration/linear_import_active.csv, linear_import_trial20.csv, active_export_stats.json

## Import plan
1. 20-row trial through the Mini's signed-in Chrome (screen.sh, after desktop_guard is idle; no new API key).
2. Read back with list_issues (label Board mirror), ingest checkpoint, audit the 20 against the Board.
3. If the trial passes, import the remaining 2,418 the same way, read back, and run the full audit.
4. If the Import/Export page is only the CLI importer and it asks for a personal API key, stop and report. Do not create a key.
5. Merge GitHub PR 111 only after the audit of imported rows passes.

## Earlier connector import (7:44 to 7:57 PM ET)
Import through the Linear connector save_issue, 15 parallel calls per batch, no rate-limit errors: 41-row
pilot plus 108 titled active rows. Five rows had moved In Progress to Done on the Board between the 7:32 and
7:56 exports; those were updated in Linear and the re-audit passed. Reports: state/linear_audit/20261204-194816,
-195659, -195742 (imported scope), -195744 (all rows).

## Tool
tools/linear_migrate.py: plan, batch, ingest, audit, export-csv, export-active.
The checkpoint is rebuilt only from a Linear read-back, never from what an importer says it created.

## Keeping the mirror current
The audit already catches drift (it found 5 changed rows within 25 minutes). Until a sync job exists, rerun:
export (read-only) -> plan -> list_issues read-back -> ingest -> audit, then fix mismatches in Linear.
A scheduled sync belongs in the existing taskboard_drift schedule, not a new mechanism.

No em dashes.
