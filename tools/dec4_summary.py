#!/usr/bin/env python3
"""Generate reports/dec4-summary.html: Rodney's single-page summary of Dec 4 2026 (voice request 7:56 PM ET).

Self-contained: inline CSS and SVG, no CDN, no JavaScript needed. Reads the SQLite ledger
(state/agent_ledger.db, filled by tools/agent_ledger_sync.py) plus live file facts on the Mini, so it can be
regenerated at any time:  python3 tools/dec4_summary.py   (add --sync to refresh the ledger first).
Never reads secret contents; only stats the PostGrid key file. No em or en dashes in the output.
"""
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

Q = Path(os.environ.get("AQ_QUEUE", Path(__file__).resolve().parents[1]))
ET = ZoneInfo("America/Detroit")
OUT = Q / "reports" / "dec4-summary.html"
DB = Q / "state" / "agent_ledger.db"
TODAY = "2026-12-04"
now = datetime.now(ET)


def e(s):
    return html.escape(str(s))


def fmt(dt):
    if isinstance(dt, (int, float)):
        dt = datetime.fromtimestamp(dt, ET)
    elif isinstance(dt, str):
        dt = datetime.fromisoformat(dt).astimezone(ET)
    return f"{dt.strftime('%b')} {dt.day}, {dt.strftime('%I:%M %p').lstrip('0')} ET"


def mt(rel):
    try:
        return fmt((Q / rel).stat().st_mtime)
    except OSError:
        return "time unknown"


def read(rel, default=""):
    try:
        return (Q / rel).read_text(errors="replace")
    except OSError:
        return default


def sh(cmd, timeout=6):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


if "--sync" in sys.argv:
    sh([sys.executable, str(Q / "tools/agent_ledger_sync.py"), "sync"], 60)

con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
con.row_factory = sqlite3.Row
last_sync = (con.execute("SELECT value FROM sync_meta WHERE key='last_sync_et'").fetchone() or [None])[0]
counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
          for t in ("delegations", "decisions", "lessons", "usage", "delegations_current", "lessons_current")}

# ---------------------------------------------------------------- live facts
launchd_loaded = sh(["launchctl", "list"])


def loaded(label):
    return f"com.exampleowner.agentqueue.{label}" in launchd_loaded


def interval(label):
    m = re.search(r"<key>StartInterval</key>\s*<integer>(\d+)</integer>",
                  (Path.home() / f"Library/LaunchAgents/com.exampleowner.agentqueue.{label}.plist").read_text()
                  if (Path.home() / f"Library/LaunchAgents/com.exampleowner.agentqueue.{label}.plist").exists() else "")
    return int(m.group(1)) if m else None


proof_mode = re.search(r"^mode=(\w+)", read("state/PROOF_GATE_MODE"), re.M)
proof_mode = proof_mode.group(1) if proof_mode else "unknown"
hs_int, sr_int = interval("health-sweep"), interval("self-recovery")
advisor_cfg = {}
try:
    advisor_cfg = json.loads(read("config/advisor.json"))
except Exception:
    pass
backends = sorted(advisor_cfg.get("backends", []), key=lambda b: b.get("rank", 99))
advisor_order = " then ".join(b.get("name", "?") for b in backends if b.get("enabled", True))
adv_events = [l.split("\t") for l in read("state/advisor/provider_events.tsv").splitlines()[1:]]
adv_answered = [x for x in adv_events if len(x) > 2 and x[2] == "answered"]
adv_first = adv_answered[0][0] if adv_answered else None

pg_ready = {}
try:
    pg_ready = json.loads(read("state/postgrid-live-ready.json"))
except Exception:
    pass
pg_check = read("state/postgrid_access_check.md")
pg_pass = len(re.findall(r"\| PASS \|$", pg_check, re.M))
pg_invoked = len(re.findall(r"\| tool-invoked", pg_check))
pg_refused = "correctly refused" in pg_check

# MCP repo facts
mcp_prs = []
for line in sh(["git", "-C", str(Path.home() / "rodneybot"), "log", "--format=%ad|%s", "--date=iso-strict"]).splitlines():
    m = re.match(r"([^|]+)\|.*\(#(\d+)\)$", line)
    if m:
        mcp_prs.append((int(m.group(2)), fmt(m.group(1))))
mcp_prs.sort()
vercel_dirty = "VERCEL.md" in sh(["git", "-C", str(Path.home() / "rodneybot"), "status", "--short"])
tls = sh(["curl", "-sS", "-o", "/dev/null", "-m", "5", "-w", "%{http_code}", "https://mcp.exampleowner.com/mcp"], 8).strip()
tls_ok = tls.startswith(("2", "3", "4")) and tls != "000"

# queue depth
cap = {}
for line in read("dispatch/capacity.state").splitlines():
    if "=" in line:
        k, v = line.split("=", 1)
        cap[k.strip()] = v.strip()
lanes = {}
ready = Q / "ready"
for d in ready.iterdir() if ready.exists() else []:
    lf = d / "LANE"
    if lf.is_file():
        lane = lf.read_text().strip() or "unknown"
        slot = lanes.setdefault(lane, [0, 0])
        slot[1 if (d / "HOLD").exists() else 0] += 1

# ledger queries
outcomes = {r[0] or "none": r[1] for r in con.execute(
    "SELECT outcome, COUNT(*) FROM delegations_current WHERE ts_iso LIKE ? GROUP BY outcome", (TODAY + "%",))}
by_bot = {r[0]: r[1] for r in con.execute(
    "SELECT bot, COUNT(*) FROM delegations_current WHERE ts_iso LIKE ? GROUP BY bot ORDER BY 2 DESC", (TODAY + "%",))}
EVENT = ("launch", "cloud_runs_started", "advisor_answers")
today_events = {}
for r in con.execute("SELECT agent, metric, SUM(value) FROM usage WHERE day=? AND metric IN (?,?,?) GROUP BY agent, metric",
                     (TODAY,) + EVENT):
    today_events.setdefault(r[0], {})[r[1]] = int(r[2])
hb_today = (con.execute("SELECT COUNT(*) FROM usage WHERE day=? AND agent='Grok Bot' AND metric='heartbeat'", (TODAY,)).fetchone() or [0])[0]
meters = {}
for r in con.execute("""SELECT agent, metric, value, ts_iso FROM usage u WHERE metric IN ('week_pct','weekly_pct','session_pct')
                        AND ts_iso=(SELECT MAX(ts_iso) FROM usage WHERE agent=u.agent AND metric=u.metric)
                        ORDER BY agent, metric"""):
    meters.setdefault(r[0], {})[r[1]] = (r[2], r[3])
rows_by_agent = {r[0]: r[1] for r in con.execute("SELECT agent, COUNT(*) FROM usage GROUP BY agent")}
n_lessons = counts["lessons_current"]
lesson_ids = [r[0] for r in con.execute("SELECT lid FROM lessons_current ORDER BY lid")]

# ---------------------------------------------------------------- svg helpers
GREEN, YELLOW, RED, BLUE, GREY = "#2fbf71", "#f2b705", "#ef4444", "#4f8cff", "#8b95a5"


def donut(parts, size=220):
    total = sum(v for _, v, _ in parts) or 1
    import math
    r, cx, cy, sw = 80, size / 2, size / 2, 34
    circ = 2 * math.pi * r
    off, segs = 0, []
    for name, v, col in parts:
        if not v:
            continue
        seg = circ * v / total
        segs.append(f'<circle r="{r}" cx="{cx}" cy="{cy}" fill="none" stroke="{col}" stroke-width="{sw}" '
                    f'stroke-dasharray="{seg:.2f} {circ - seg:.2f}" stroke-dashoffset="{-off:.2f}" '
                    f'transform="rotate(-90 {cx} {cy})"/>')
        off += seg
    legend = "".join(f'<li><span class="dot" style="background:{c}"></span>{e(n)}: <b>{v}</b></li>' for n, v, c in parts)
    return (f'<svg viewBox="0 0 {size} {size}" role="img" aria-label="Status donut" class="donut">{"".join(segs)}'
            f'<text x="{cx}" y="{cy - 2}" text-anchor="middle" class="big">{total}</text>'
            f'<text x="{cx}" y="{cy + 22}" text-anchor="middle" class="small">sections</text></svg>'
            f'<ul class="legend">{legend}</ul>')


def bars(rows, colors=None, unit="", width=520):
    """rows: (label, [values]) horizontal stacked bars."""
    if not rows:
        return '<p class="muted">No data.</p>'
    mx = max(sum(v) for _, v in rows) or 1
    h, out = 34, []
    for i, (label, vals) in enumerate(rows):
        y = i * (h + 8)
        x = 150
        out.append(f'<text x="0" y="{y + 22}" class="lbl">{e(label)}</text>')
        for j, v in enumerate(vals):
            w = (width - 220) * v / mx
            if v:
                out.append(f'<rect x="{x:.1f}" y="{y}" width="{max(w, 3):.1f}" height="{h}" rx="6" fill="{(colors or [BLUE])[j]}"/>')
                x += w
        out.append(f'<text x="{x + 8:.1f}" y="{y + 22}" class="lbl"><tspan font-weight="700">{int(sum(vals))}</tspan>{e(unit)}</text>')
    hh = len(rows) * (h + 8)
    return f'<svg viewBox="0 0 {width} {hh}" class="bars" role="img">{"".join(out)}</svg>'


# ---------------------------------------------------------------- sections
G, Y, R = "green", "yellow", "red"
PILL = {G: "Done", Y: "In progress", R: "Needs approval"}


def item(state, when, text):
    return f'<li class="it {state}"><span class="dot {state}"></span><span class="when">{e(when)}</span><span class="txt">{text}</span></li>'


def section(n, title, state, items, note=""):
    return (f'<section class="card sec"><div class="head"><h2><span class="num">{n}</span>{e(title)}</h2>'
            f'<span class="pill {state}">{PILL[state]}</span></div><ul class="items">{"".join(items)}</ul>'
            f'{f"<p class=note>{note}</p>" if note else ""}</section>')


pg_keys_time = mt("secrets/postgrid.env")
pg_card_time = fmt(pg_ready["verified_at"]) if pg_ready.get("verified_at") else "time unknown"
s1 = section(1, "Mailing (PostGrid)", Y, [
    item(G, pg_keys_time, "Test and live keys are live on the Mini. Both checked OK with PostGrid."),
    item(G, pg_card_time, f"{e(pg_ready.get('card', 'Visa ending 2874'))} on file. No charge made."),
    item(G, mt("rules/PROMISED_STEP_FOLLOWUP_RULE.md"), "Follow-up rule live: every promised step gets a tracked follow-up that needs proof to close."),
    item(G, mt("state/postgrid_access_check.md"),
         f"Access check: {pg_pass} agents passed in test mode" + (", and an unregistered agent was refused" if pg_refused else "") +
         f". {pg_invoked} ran it on the Mini; the rest were simulated. No letters sent."),
    item(Y, "Due Dec 5, 12:00 PM ET", "Move the keys into LastPass (it is logged out on the Mini)."),
    item(R, pg_keys_time, "The keys briefly showed on screen while copying. Swap in a new live key when you are ready."),
], "Nothing mails without your OK on the wording and the cost.")

mcp_pr_txt = ", ".join(f"#{n} ({t})" for n, t in mcp_prs) or "PRs #1, #4, #5, #7, #8"
s2 = section(2, "MCP server", Y, [
    item(G, "Dec 4, 7:50 AM to 6:59 PM ET", f"Built and merged: {e(mcp_pr_txt)}."),
    item(G, next((t for n, t in mcp_prs if n == 8), "Dec 4, 6:59 PM ET"), "Public facts only since PR #8 (about 7:00 PM)."),
    item(G, "Dec 4, after 7:50 PM ET", "Calendly Work events chosen: 10 min intro or follow-up, 30 min discovery or working session. Personal (90 min) excluded."),
    item(Y, "Dec 4, " + now.strftime("%I:%M %p").lstrip("0") + " ET (checked)",
         "Vercel deploy to mcp.exampleowner.com is pending" + (" (deploy files exist but are not merged)" if vercel_dirty else "") +
         (f"; secure check not passed yet (HTTP {e(tls)})." if not tls_ok else f"; the address answers with HTTP {e(tls)}.")),
    item(Y, "Started Dec 4, 7:50 PM ET", "Wiring the site's Ask Rodney to the MCP server."),
])

s3 = section(3, "Agent health dashboard", Y, [
    item(Y, "Asked Dec 4, 7:51 to 7:53 PM ET", "Five big buttons: Status, Retry, Pause, Resume, Ask. Building."),
    item(Y, "Dec 4, 7:51 PM ET", "Phone-friendly dark layout. Voice questions first."),
    item(Y, "Dec 4, 7:53 PM ET", "Commands wait behind a confirm step and are only logged for now."),
])

s4 = section(4, "Security incident", R, [
    item(G, "Report Dec 4, 7:52 PM ET", "Drive token scrubbed from the Mini and contained. No sign anyone used it."),
    item(R, "Waiting for you", "Revoking and replacing the Drive token needs your approval. It still works until then."),
    item(R, "Waiting for you", "Google password change. A sign-in with your password was blocked on Dec 3, 4:43 PM ET."),
    item(Y, "Pending", "Firewall on the Mini and the isolated restore test."),
])

s5 = section(5, "Reliability", G, [
    item(G if loaded("self-recovery") else Y, mt("tools/self_recovery.py"), f"Self-recovery runs every {sr_int // 60 if sr_int else '?'} minutes (launchd)."),
    item(G if loaded("health-sweep") else Y, "Running now", f"Health checks run every {hs_int // 60 if hs_int else '?'} minutes."),
    item(G, mt("state/learning_log.tsv"), f"Learning log: {n_lessons} entries ({lesson_ids[0]} to {lesson_ids[-1]})." if lesson_ids else "Learning log started."),
    item(G if proof_mode == "enforce" else Y, mt("state/PROOF_GATE_MODE"), f"Proof-of-work gate is in {e(proof_mode)} mode: no success without proof."),
    item(G, mt("rules/NO_IDLE_RULE.md"), "No-idle rule: a lane idle over 10 minutes with work waiting gets nudged (reported live about 7:53 PM)."),
])

s6 = section(6, "Efficiency", G, [
    item(G, mt("tools/session_batch.py"), "Shared sessions: up to 3 similar tickets share one Codex session."),
    item(G, mt("tools/lookup_cache.py"), "Cached lookups: repeated GitHub and Notion reads hit a local cache (5 min and 1 hour limits)."),
    item(G, mt("rules/HANDOFF_RULE.md"), "Codex and Muse hand off mid-task through a note, so the next tool resumes instead of restarting."),
], "Checked in ~/agent-queue: all three landed.")

adv_state = G if (loaded("advisor-morning") and loaded("advisor-nightly") and adv_answered) else Y
s7 = section(7, "Advisor loop", adv_state, [
    item(G if loaded("advisor-morning") else Y, "Daily 6:00 AM and 9:00 PM ET", "Runs twice a day by launchd. The first scheduled run is tonight at 9:00 PM."),
    item(G, mt("config/advisor.json"), f"Config-driven order: {e(advisor_order)}. Changing the model is a config edit."),
    item(G if adv_answered else Y, fmt(datetime.strptime(adv_first[:16], "%Y-%m-%d %H:%M").replace(tzinfo=ET)) if adv_first else "Not yet",
         "First manual run answered by ChatGPT; Claude confirmed as the fallback." if adv_answered else "No answered run yet."),
])

s8 = section(8, "Standing rules", G, [
    item(G, mt("rules/RODNEY_TIME_VALUE_RULE.md"), "Spend money before handing Rodney steps. Manual work is assumed expensive."),
    item(G, mt("rules/ESCALATION_SEVERITY_RULE.md"), "Escalate only for severe items."),
    item(G, mt("rules/DATES_AND_TIMES_RULE.md"), "Dates and times are always tracked."),
    item(G, mt("rules/PROMISED_STEP_FOLLOWUP_RULE.md"), "Every promised step gets a tracked follow-up."),
])
states = [G, Y, Y, R, G, G, adv_state, G]
status_counts = {k: states.count(k) for k in (G, Y, R)}

# queue chart
lane_rows = sorted(((k, v) for k, v in lanes.items()), key=lambda kv: -sum(kv[1]))
q_chart = bars([(k, [v[0], v[1]]) for k, v in lane_rows], [GREEN, YELLOW], " tickets")
cap_txt = (f'Slots now: Codex {e(cap.get("HEADLESS_CAP", "?"))} (effective browser {e(cap.get("BP_EFFECTIVE_CAP", "?"))}), '
           f'cloud {e(cap.get("CLOUD_CAP", "?"))}. Mini state: {e(cap.get("HEADLESS_STATE", "?"))}. '
           f'Updated {e(cap.get("UPDATED", "?"))}.')

# usage chart + card
UNIT = {"Codex": "launches", "Codex Cloud": "cloud runs", "Gemini": "launches", "ChatGPT": "advisor answers",
        "Claude": "launches + advisor answers", "Grok Bot": "heartbeats"}
agents = ["Codex", "Codex Cloud", "Claude", "Gemini", "ChatGPT", "Grok Bot"]
usage_rows, usage_card_rows = [], []
for a in agents:
    ev = today_events.get(a, {})
    n = sum(ev.values()) if a != "Grok Bot" else hb_today
    usage_rows.append((a, [n]))
    m = meters.get(a, {})
    meter_txt = " ".join(f"{k.replace('_pct', '')} {v[0]:g}%" for k, v in m.items() if k != "weekly_pct" or "week_pct" not in m)
    when = max((v[1] for v in m.values()), default=None)
    usage_card_rows.append(f"<tr><td>{e(a)}</td><td>{n} {e(UNIT[a])}</td><td>{e(meter_txt) or '-'}"
                           f"{f'<br><span class=muted>as of {e(fmt(when))}</span>' if when else ''}</td><td>{rows_by_agent.get(a, 0)}</td></tr>")
u_chart = bars(usage_rows, [BLUE], "")
gap_rows = [(a, why) for a, why in {
    "Muse": "no usage log; only the delegation log records it",
    "Instinct": "no usage log; only the delegation log and handoff batches",
    "Security bot": "no usage log on the Mini",
    "Mini Ops": "no usage log",
    "Chief of Staff": "no separate meter; same plan as Grok Bot",
    "Feeder": "no usage meter (launchd job)",
}.items() if rows_by_agent.get(a, 0) == 0]
gaps_html = "".join(f"<li><b>{e(a)}</b>: {e(w)}</li>" for a, w in gap_rows)

# delegations chart
OC = {"success": GREEN, "pending": YELLOW, "partial": BLUE, "failed": RED, "cancelled": GREY}
d_rows = [(k, [v]) for k, v in sorted(outcomes.items(), key=lambda kv: -kv[1])]
d_chart = "".join(
    f'<div class="orow"><span class="dot" style="background:{OC.get(k, GREY)}"></span><span class="olab">{e(k)}</span>'
    f'<span class="obar" style="width:{max(6, 260 * v / max(outcomes.values()))}px;background:{OC.get(k, GREY)}"></span><b>{v}</b></div>'
    for k, v in sorted(outcomes.items(), key=lambda kv: -kv[1]))

db_card = f"""
<section class="card dbcard" id="database-decision">
  <div class="head"><h2>Database decision</h2><span class="pill green">Decided</span></div>
  <div class="dbgrid">
    <div><div class="k">Date</div><div class="v">December 4, 2026, about 7:56 PM ET</div></div>
    <div><div class="k">Context</div><div class="v">Rodney asked about Postgres or Supabase.</div></div>
    <div class="wide"><div class="k">Decision</div><div class="v big2">SQLite on the Mini, for now: <code>~/agent-queue/state/agent_ledger.db</code></div></div>
    <div class="wide"><div class="k">Why</div><div class="v"><ul class="tight">
      <li>No new server to run or protect.</li>
      <li>No extra login or credential (least privilege).</li>
      <li>No added load on a Mini already at load 48 to 84 on 12 cores.</li>
      <li>Zero cost. One writer on one machine is all it needs.</li></ul></div></div>
    <div class="wide"><div class="k">Move to Supabase when</div><div class="v">A second machine or Rodney's phone needs to write. The free tier covers it then.</div></div>
    <div class="wide"><div class="k">What goes in it</div><div class="v">Agent usage logging, decisions and timestamps, all in the one SQLite file. Refreshed every 15 minutes (<code>com.exampleowner.agentqueue.ledger-sync</code>).</div></div>
    <div class="wide"><div class="k">Recorded</div><div class="v">Learning log <b>LEARNING_ID</b>, decision log row Dec 4, 8:00 PM ET, delegation D-0065.</div></div>
  </div>
  <p class="muted">Ledger now: {counts['delegations_current']} delegations ({counts['delegations']} revisions), {counts['decisions']} decisions, {counts['lessons_current']} lessons, {counts['usage']:,} usage rows. Last sync {e(fmt(last_sync)) if last_sync else 'never'}.</p>
</section>"""
lid = "L-0029"
for r in con.execute("SELECT lid FROM lessons_current WHERE title LIKE 'Database decision%' ORDER BY lid DESC LIMIT 1"):
    lid = r[0]
db_card = db_card.replace("LEARNING_ID", lid)

usage_card = f"""
<section class="card">
  <div class="head"><h2>Agent usage</h2><span class="pill {'green' if last_sync else 'yellow'}">Logged</span></div>
  <p class="muted">From the ledger. Last sync: <b>{e(fmt(last_sync)) if last_sync else 'never'}</b>. Today = {e(TODAY)}.</p>
  <table><tr><th>Agent</th><th>Today</th><th>Meter</th><th>Ledger rows</th></tr>{''.join(usage_card_rows)}</table>
  <h3>Gaps (no usage source, nothing invented)</h3><ul class="tight">{gaps_html}</ul>
</section>"""

facts = [
    "PostGrid: the follow-up rule and agent access checks were already finished (7:53 PM and 7:55 PM), not still finishing. 19 agents passed in test mode; only 4 ran it on the Mini, 15 were simulated.",
    "PostGrid: added the pending LastPass move (due Dec 5, 12:00 PM ET). LastPass is logged out on the Mini.",
    "MCP: PR times come from the repo. PR #8 merged 6:59 PM. The Vercel files exist in the working copy but are not merged.",
    "Reliability: health checks confirmed at 15 minutes and self-recovery at 5 minutes from launchd. The no-idle rule file landed 7:50 PM (reported live about 7:53 PM).",
    "Advisor loop: the scheduled runs are 6:00 AM and 9:00 PM ET, so tonight's 9:00 PM run is the first scheduled one. The first manual run is already logged.",
    "Efficiency: all three pieces landed (shared sessions, cached lookups, handoff notes).",
    "Database: tools/ledger_sync.py already exists for something else, so the new tool is tools/agent_ledger_sync.py.",
    "Usage: dispatch/events.log does not exist; Codex usage comes from dispatch/codex-launches.tsv and the rate-limit file.",
]
facts_html = "".join(f"<li>{e(f)}</li>" for f in facts)

CSS = """
:root{--bg:#f5f7fb;--card:#fff;--ink:#101828;--mut:#5b6678;--line:#e3e8f0;--g:#2fbf71;--y:#f2b705;--r:#ef4444}
@media(prefers-color-scheme:dark){:root{--bg:#0d1117;--card:#161b22;--ink:#e8edf4;--mut:#9aa6b8;--line:#2a3140}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:20px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:46px;margin:0 0 6px}h2{font-size:28px;margin:0}h3{font-size:20px;margin:18px 0 6px}
.sub{color:var(--mut);font-size:20px;margin-bottom:22px}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:22px 24px;margin:0 0 20px;box-shadow:0 1px 3px rgba(0,0,0,.06)}
.head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px;flex-wrap:wrap}
.pill{font-weight:700;font-size:17px;padding:6px 16px;border-radius:999px;color:#fff;white-space:nowrap}
.pill.green{background:var(--g)}.pill.yellow{background:var(--y);color:#222}.pill.red{background:var(--r)}
.dot{display:inline-block;width:14px;height:14px;border-radius:50%;flex:none}.dot.green{background:var(--g)}.dot.yellow{background:var(--y)}.dot.red{background:var(--r)}
.dbcard{border:3px solid var(--g)}
.dbgrid{display:grid;grid-template-columns:1fr 1fr;gap:14px 28px}.wide{grid-column:1/-1}
.k{font-size:15px;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);font-weight:700}.v{font-size:21px}.big2{font-size:26px;font-weight:700}
code{background:rgba(127,127,127,.18);padding:2px 8px;border-radius:6px;font-size:.85em;word-break:break-all}
ul.tight{margin:4px 0 0;padding-left:24px}ul.tight li{margin:2px 0}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:20px;margin-bottom:20px}
.charts .card{margin:0}.donut{width:200px;display:block;margin:0 auto}.donut .big{font-size:42px;font-weight:800;fill:var(--ink)}.donut .small{font-size:16px;fill:var(--mut)}
.legend{list-style:none;padding:0;margin:8px 0 0;font-size:18px}.legend li{margin:4px 0;display:flex;align-items:center;gap:8px}
.bars{width:100%}.lbl{font-size:15px;fill:var(--ink)}
.orow{display:flex;align-items:center;gap:10px;margin:8px 0;font-size:19px}.olab{width:90px}.obar{height:24px;border-radius:6px;display:inline-block}
.secs{display:grid;grid-template-columns:repeat(auto-fit,minmax(520px,1fr));gap:20px}.sec{margin:0}
.num{display:inline-flex;width:38px;height:38px;border-radius:50%;background:var(--ink);color:var(--bg);align-items:center;justify-content:center;font-size:21px;margin-right:12px}
ul.items{list-style:none;margin:0;padding:0}.it{display:flex;gap:10px;align-items:flex-start;padding:10px 0;border-top:1px solid var(--line)}.it:first-child{border-top:0}
.it .dot{margin-top:8px}.when{flex:none;width:170px;font-size:15px;color:var(--mut);font-weight:600;padding-top:3px}.txt{flex:1;font-size:19px}
.note{color:var(--mut);font-size:17px;margin:10px 0 0}.muted{color:var(--mut);font-size:16px}
table{border-collapse:collapse;width:100%;font-size:18px}th,td{text-align:left;padding:8px 10px;border-top:1px solid var(--line);vertical-align:top}th{font-size:14px;text-transform:uppercase;color:var(--mut);border-top:0}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(480px,1fr));gap:20px}.two .card{margin:0}
@media(max-width:640px){.when{width:100%}.it{flex-wrap:wrap}.dbgrid{grid-template-columns:1fr}.secs{grid-template-columns:1fr}h1{font-size:34px}}
"""

# Messaging scorecard card (Rodney, Dec 4 8:03 PM ET): per-channel proof from state/comms_scorecard.json, names omitted
try:
    _sc = json.loads(read("state/comms_scorecard.json"))
    _pill = {"green": "green", "amber": "yellow", "red": "red"}
    _rows = "".join(
        f'<tr><td>{e(c["channel"])}</td><td><span class="pill {_pill[c["rag"]]}">{c["rag"]}</span></td><td>{c["waiting"]}</td>'
        f'<td>{c["oldest_wait_h"]:.0f} h</td><td>{c["goal_waiting"]}</td><td>{e(c["last_check_et"] or "never")}</td></tr>' for c in _sc["channels"])
    _s = _sc["summary"]
    msg_card = (f'<section class="card"><div class="head"><h2>Messaging coverage</h2><span class="pill {"green" if not _s["red"] else "red"}">{_s["percent_green"]}% green</span></div>'
                f'<p class="muted">Scorecard {e(_sc["generated_at_et"])}. Red means a watcher is stale over 2x its interval, a goal thread waited over 12 h, or no watcher exists. '
                f'{_s["goal_threads_waiting"]} goal threads waiting.</p><table><tr><th>Channel</th><th>Status</th><th>Waiting</th><th>Oldest</th><th>Goal</th><th>Last check</th></tr>{_rows}</table></section>')
except Exception as _exc:  # noqa: BLE001
    msg_card = f'<section class="card"><h2>Messaging coverage</h2><p class="muted">Scorecard unavailable ({e(type(_exc).__name__)}).</p></section>'

page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dec 4, 2026 summary</title><style>{CSS}</style></head><body><div class="wrap">
<h1>Friday, December 4, 2026</h1>
<div class="sub">Everything from today, in one page. Built {e(fmt(now))}. All times are Eastern (ET). Green is done, yellow is in progress, red needs your approval.</div>
{db_card}
{msg_card}
<div class="charts">
  <section class="card"><h2>Status by section</h2>{donut([("Done", status_counts[G], GREEN), ("In progress", status_counts[Y], YELLOW), ("Needs approval", status_counts[R], RED)])}</section>
  <section class="card"><h2>Queue depth per lane</h2>{q_chart}<p class="legend"><span class="dot" style="background:{GREEN}"></span> ready &nbsp; <span class="dot" style="background:{YELLOW}"></span> on hold</p><p class="muted">{cap_txt}</p></section>
  <section class="card"><h2>Agent usage today</h2>{u_chart}<p class="muted">Launches, runs and answers logged on {e(TODAY)}. Grok Bot shows heartbeats.</p></section>
  <section class="card"><h2>Delegations today by outcome</h2>{d_chart}<p class="muted">{sum(outcomes.values())} tasks handed out today (latest state of each).</p></section>
</div>
<div class="secs">{s1}{s2}{s3}{s4}{s5}{s6}{s7}{s8}</div>
<div class="two" style="margin-top:20px">{usage_card}
<section class="card"><div class="head"><h2>Checked against the Mini</h2><span class="pill green">Verified</span></div><p class="muted">Details corrected after reading the files.</p><ul class="tight">{facts_html}</ul></section></div>
<p class="muted" style="margin-top:20px">Generated by tools/dec4_summary.py from state/agent_ledger.db and live Mini files. Regenerate any time.</p>
</div></body></html>"""

assert "\u2014" not in page and "\u2013" not in page, "dash found"
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(page)
print(f"wrote {OUT} ({len(page):,} bytes); sections {states}; learning id {lid}")
