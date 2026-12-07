#!/usr/bin/env python3
"""ATS board sweep (Ashby/Lever need workplaceType=Remote: T-11544 found isRemote=true roles were hybrid)

ATS board sweep (Grok 5 AM bottleneck fix, Nov 22 2026).

Bottleneck: headless lane starved (eligible=0, IDLE-ALERT 70 min) because every
discover_expand job source was exhausted, while public Greenhouse/Ashby/Lever board
APIs still had fresh US-remote Senior/Staff roles (manual sweep 05:06 ET found 14
apply_guard-clean roles across 10 companies).

What it does: fetch public board JSON for COMPANIES (env/ats-companies.txt extends it),
keep Senior/Staff/Principal/Lead engineer roles that are remote and not non-US, write
~/T-<id>-source-roles-ats-sweep-<stamp>/evidence/roles.tsv + RESULT.md STATUS: SUCCESS,
then call apply_stager.maybe_stage(force=True). apply_stager does all dedupe, company
caps (apply_guard), exclusions and active-interview filtering, and stages 5-role
headless apply batches. No applying here, no signed-in sessions, public APIs only.
Usage: python3 tools/ats_board_sweep.py [--dry-run]
"""
import json, re, sys, csv, datetime as dt, urllib.error, urllib.request, concurrent.futures as cf
from pathlib import Path
TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
HOME = Path.home(); Q = HOME / "agent-queue"
GH = "zocdoc hinge tinder match nextdoor strava peloton calm headspace noom ro hims oura evernote quizlet coursera chegg masterclass patreon substack medium buzzfeed vox nytimes washingtonpost axios bumble grubhub gopuff rover wayfair etsy poshmark thredup stitchfix offerup houzz zillow redfin opendoor compass apartmentlist zwift tempus flatiron color devoted cityblock included omadahealth hingehealth sword lyrahealth modernhealth talkspace springhealth virta carbonhealth onemedical nomihealth garnerhealth capitalrx truepill alto curative everlywell clipboardhealth incredible nuna tebra athenahealth kinsa rula brightline found cedar collectivehealth sondermind abnormalsecurity 1password bitwarden tailscale chainguard snyk wiz lacework drata secureframe crowdstrike sumologic newrelic mixpanel heap fullstory logrocket segment braze iterable klaviyo attentive sendbird stream ably livekit daily mux cloudinary contentful sanity storyblok algolia elastic typesense pinecone weaviate qdrant chroma huggingface together fireworksai anyscale weightsandbiases labelbox snorkelai runpod lambda coreweave crusoe gitlab cloudflare airtable figma discord robinhood company-06 databricks datadog mongodb twilio okta elastic hashicorp pagerduty dropbox reddit duolingo affirm chime brex gusto lattice webflow grammarly samsara anthropic scaleai instacart lyft pinterest squarespace toast vercel planetscale netlify fivetran amplitude mercury carta flexport checkr calendly asana nerdwallet headway oscar cerebral spring thumbtack faire wealthfront betterment sofi justworks dbtlabsinc honeycomb launchdarkly postman grafanalabs cockroachlabs sourcegraph1 temporaltechnologies".split()
AS = "ashby kikoff method fern stainless speakeasy inngest trigger convex neon turso tinybird motherduck airbyte dagster prefect hightower unify clay attio twenty cal dub loops knock novu courier liveblocks tldraw pitch gamma tome descript captions opus synthesia heygen tavus suno pika ideogram krea lovable bolt stackblitz codeium sourcegraph greptile coderabbit graphite tabnine factory cognition magic poolside augment imbue adept fixie vapi bland retellai hume deepgram assemblyai cartesia rime lmnt playht openai notion ramp linear retool supabase vanta deel posthog replit anysphere modal perplexity-ai sentry clerk resend browserbase baseten sierra decagon harvey hex mintlify warp zapier plain watershed company-26 runway character pylon cohere".split()
LV = "wealthsimple shopify eventbrite brilliant mozilla jamf ro attentive outschool kraken gemini plaid netflix palantir spotify zoox whoop".split()
extra = Q / "ats-companies.txt"
if extra.exists():
    for line in extra.read_text().splitlines():
        p = line.split()
        if len(p) == 2 and p[0] in ("gh", "ashby", "lever"):
            {"gh": GH, "ashby": AS, "lever": LV}[p[0]].append(p[1])
OK = re.compile(r"(?i)^(?=.*\b(engineer|developer)\b)(?=.*(ios|swift|react|mobile|full.?stack|frontend|front.end|product engineer|\bai\b|llm|applied|agent|forward deployed|typescript|software engineer|backend|platform)).*")
BAD = re.compile(r"(?i)(intern\b|new grad|junior|manager|director|head of|\bvp\b|android|kotlin|hardware|firmware|embedded|\bII\b|\bI\b|associate|early career)")
LVL = re.compile(r"(?i)(senior|staff|principal|lead|sr\.?)")
NONUS = re.compile(r"(?i)(canada|\buk\b|london|europe|emea|india|bengaluru|apac|germany|brazil|mexico|ireland|toronto|australia|japan|singapore|poland|spain|israel|amsterdam|berlin|paris|stockholm|sweden|latam)")
def unique_slugs(items):
    """Preserve order, drop duplicate slugs (ats-companies.txt can restate builtin names)."""
    out, seen = [], set()
    for slug in items:
        key = str(slug).strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(str(slug).strip())
    return out


def parse_ats_kinds(raw):
    """Map --ats greenhouse,lever (or gh,lever,ashby) to gh/ashby/lever."""
    aliases = {
        "gh": "gh", "greenhouse": "gh",
        "lever": "lever", "lv": "lever",
        "ashby": "ashby", "as": "ashby",
    }
    kinds = []
    for part in (raw or "gh,ashby,lever").split(","):
        key = aliases.get(part.strip().lower())
        if key and key not in kinds:
            kinds.append(key)
    return kinds or ["gh", "ashby", "lever"]


def rotate_slice(items, cursor=0, limit=None):
    """Return (slice, next_cursor). limit=None means the full list from index 0 (legacy sweep)."""
    items = list(items)
    if not items:
        return [], 0
    if limit is None:
        return items, 0
    limit = max(0, int(limit))
    if limit == 0:
        return [], int(cursor) % len(items)
    cur = int(cursor) % len(items)
    if limit >= len(items):
        return items[cur:] + items[:cur], cur
    end = cur + limit
    if end <= len(items):
        return items[cur:end], end % len(items)
    return items[cur:] + items[:end - len(items)], end % len(items)


def read_cursor(path):
    try:
        return int(Path(path).read_text().strip() or "0")
    except (OSError, ValueError):
        return 0


def write_cursor(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(int(value)))


def parse_args(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Public Greenhouse/Ashby/Lever board sweep")
    ap.add_argument("--dry-run", action="store_true", help="Print counts; do not write backlogs or stage")
    ap.add_argument("--ats", default="gh,ashby,lever",
                    help="Comma list: greenhouse,lever,ashby (or gh,lever,ashby)")
    ap.add_argument("--limit", type=int, default=None,
                    help="Max boards to fetch this pass. Omit for a full sweep.")
    ap.add_argument("--cursor", default=None,
                    help="Path to an integer cursor file. Only used with --limit.")
    return ap.parse_args(argv)


def get(u):
    try:
        return json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=20))
    except Exception:
        return None


def fetch_board(url, opener=None):
    """Fetch a public ATS board JSON and return {status, data, error}. opener is for tests."""
    if opener:
        return opener(url)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            status = getattr(resp, "status", 200) or 200
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                return {"status": status, "data": None, "error": "invalid-json"}
            return {"status": status, "data": data, "error": ""}
    except urllib.error.HTTPError as e:
        return {"status": int(e.code), "data": None, "error": f"HTTP {e.code}"}
    except Exception as e:  # noqa: BLE001
        return {"status": 0, "data": None, "error": type(e).__name__}


def ash_board(slug, opener=None):
    """Live Ashby board status. A 404/empty/error board is unavailable, not a zero-job board (PM-044)."""
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
    got = fetch_board(url, opener=opener)
    status, data, err = got.get("status") or 0, got.get("data"), got.get("error") or ""
    if status in (404, 410) or data is None or err:
        return {"ok": False, "status": status, "jobs": [], "reason": "ashby-board-unavailable", "url": url}
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if jobs is None:
        return {"ok": False, "status": status, "jobs": [], "reason": "ashby-board-unavailable", "url": url}
    return {"ok": True, "status": status or 200, "jobs": jobs, "reason": "ok", "url": url}


def live_openings(board, indexed_urls=None):
    """Count only openings confirmed on a live board. Indexed remnants are unverified when the board is down."""
    indexed = [u for u in (indexed_urls or []) if u]
    if not board.get("ok"):
        return {"count": 0, "verified": [], "unverified_indexed": indexed,
                "reason": board.get("reason") or "board-unavailable"}
    live = []
    for j in board.get("jobs") or []:
        if isinstance(j, dict):
            u = j.get("jobUrl") or j.get("url") or j.get("absolute_url") or ""
            if u:
                live.append(u)
        elif j:
            live.append(str(j))
    live_set = set(live)
    if indexed:
        verified = [u for u in indexed if u in live_set]
        unverified = [u for u in indexed if u not in live_set]
        return {"count": len(verified), "verified": verified, "unverified_indexed": unverified, "reason": "ok"}
    return {"count": len(live), "verified": live, "unverified_indexed": [], "reason": "ok"}
def posting_date(kind, job):
    """Original publish time from a public board record: (iso_utc_or_empty, source).
    Ashby publishedAt, Greenhouse first_published (updated_at only as a marked fallback), Lever createdAt (epoch ms)."""
    import datetime as _dt
    job = job if isinstance(job, dict) else {}
    def iso(v):
        if v in (None, "") or isinstance(v, bool):
            return ""
        try:
            if isinstance(v, (int, float)) or str(v).strip().isdigit():
                n = float(v)
                n = n / 1000.0 if n > 10_000_000_000 else n
                if n < 1_000_000_000:
                    return ""
                return _dt.datetime.fromtimestamp(n, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            d = _dt.datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=_dt.timezone.utc)
            return d.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, OverflowError, OSError):
            return ""
    if kind in ("ashby", "as"):
        return (iso(job.get("publishedAt")), "ashby publishedAt") if iso(job.get("publishedAt")) else ("", "")
    if kind in ("gh", "greenhouse"):
        if iso(job.get("first_published")):
            return iso(job.get("first_published")), "greenhouse first_published"
        if iso(job.get("updated_at")):
            return iso(job.get("updated_at")), "greenhouse updated_at (fallback, not original publish)"
        return "", ""
    if kind == "lever":
        return (iso(job.get("createdAt")), "lever createdAt") if iso(job.get("createdAt")) else ("", "")
    return "", ""


def gh_dated(t):
    d = get(f"https://boards-api.greenhouse.io/v1/boards/{t}/jobs") or {}
    return [(t, j["title"], j.get("location", {}).get("name", ""), j["absolute_url"], "greenhouse", *posting_date("gh", j)) for j in d.get("jobs", [])]
def ash_dated(t):
    d = get(f"https://api.ashbyhq.com/posting-api/job-board/{t}?includeCompensation=true") or {}
    return [(t, j["title"], (j.get("location", "") + (" Remote" if (j.get("workplaceType") or "").lower() == "remote" else " Hybrid-or-onsite")), j["jobUrl"], "ashby", *posting_date("ashby", j)) for j in d.get("jobs", [])]
def lv_dated(t):
    d = get(f"https://api.lever.co/v0/postings/{t}?mode=json") or []
    return [(t, j["text"], j.get("categories", {}).get("location", "") + (" Remote" if (j.get("workplaceType") or "").lower() == "remote" else " Hybrid-or-onsite"), j["hostedUrl"], "lever", *posting_date("lever", j)) for j in d]
def gh(t):
    return [r[:5] for r in gh_dated(t)]
def ash(t):
    return [r[:5] for r in ash_dated(t)]
def lv(t):
    return [r[:5] for r in lv_dated(t)]
def selected_board_jobs(kinds=None, limit=None, cursor=0):
    """Boards to fetch this pass: (fetch_fn, slug) list plus the next cursor."""
    kinds = kinds or ["gh", "ashby", "lever"]
    jobs = []
    if "gh" in kinds:
        jobs += [(gh_dated, t) for t in unique_slugs(GH)]
    if "ashby" in kinds:
        jobs += [(ash_dated, t) for t in unique_slugs(AS)]
    if "lever" in kinds:
        jobs += [(lv_dated, t) for t in unique_slugs(LV)]
    sliced, nxt = rotate_slice(jobs, cursor=cursor, limit=limit)
    return sliced, nxt, len(jobs)


def sweep(kinds=None, limit=None, cursor=0):
    jobs, nxt, catalog = selected_board_jobs(kinds=kinds, limit=limit, cursor=cursor)
    rows = []
    if jobs:
        with cf.ThreadPoolExecutor(12) as ex:
            for r in ex.map(lambda f: f[0](f[1]), jobs):
                rows += r
    out = []
    for c, t, l, u, s, pub, psrc in rows:
        if OK.search(t) and not BAD.search(t) and LVL.search(t) and re.search(r"(?i)remote", l) and not re.search(r"(?i)hybrid|onsite|on-site|in office", l) and not NONUS.search(l):
            out.append({"company": c.replace("-", " ").title(), "title": t, "location": l.strip(), "url": u, "source": s + " public board API", "posted_at": pub, "date_source": psrc})
    return len(rows), out
def to_instinct_backlog(good, path=None, held=None):
    """COS-44: while Codex is held, apply_stager cannot run headless batches, so clean Greenhouse and Lever roles sat unused
    (21:30 sweep: 20 eligible -> 0 batches). Hand them to the Instinct backlog that build_batch.instinct already reads
    (Ashby roles reach Dots through the board rotation). Dedupe by URL; build_batch re-checks the Jobs Sheet and caps."""
    # Rodney (Nov 23 7:34 AM ET): Greenhouse and Lever roles go to Instinct always, not only while Codex is held.
    path = path or (Q / "handoffs" / "instinct-apply-backlog.tsv")
    have = set()
    if path.exists():
        have = {r.get("url") for r in csv.DictReader(open(path), delimiter="\t")}
    rows = [r for r in good if r["source"].split()[0] in ("greenhouse", "lever") and r["url"] not in have]
    new = not path.exists()
    with open(path, "a", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        if new: w.writerow(["company", "role", "url", "reason", "source"])
        for r in rows: w.writerow([r["company"], r["title"], r["url"], "public ATS sweep role (Greenhouse or Lever) for Instinct", "ats-sweep"])
    return len(rows)

def to_dots_captcha(good, path=None):
    """t1151u: Ashby hosted forms carry reCAPTCHA, so clean Ashby roles always go to the Dots lane,
    whether or not Codex is held. Dedupe by URL. Status pending."""
    import apply_stager as a
    path = Path(path or (Q / "handoffs" / "ashby-captcha.tsv"))
    ashby = [r for r in good if "ashbyhq.com" in str(r.get("url") or "").lower()]
    if not ashby:
        return 0
    return a.route_to_dots(Q, ashby, dt.datetime.now(), dry_run=False)

def main(argv=None):
    args = parse_args(argv)
    dry = args.dry_run
    kinds = parse_ats_kinds(args.ats)
    cursor = read_cursor(args.cursor) if args.cursor and args.limit is not None else 0
    jobs, nxt, catalog = selected_board_jobs(kinds=kinds, limit=args.limit, cursor=cursor)
    total, roles = sweep(kinds=kinds, limit=args.limit, cursor=cursor)
    if args.cursor and args.limit is not None and not dry:
        write_cursor(args.cursor, nxt)
    import apply_stager as a
    good = a.eligible([dict(r, source_task="T-x") for r in roles], Q, HOME, dt.date.today())
    print(f"ats_board_sweep: ats={','.join(kinds)} boards={len(jobs)}/{catalog} cursor={cursor}->{nxt if args.limit is not None else cursor} postings={total} candidates={len(roles)} apply_guard_clean={len(good)}")
    if dry or not good:
        return 0
    print(f"ats_board_sweep: instinct_backlog_added={to_instinct_backlog(good)}")
    print(f"ats_board_sweep: dots_captcha_added={to_dots_captcha(good)}")
    rest = [r for r in good if r["source"].split()[0] not in ("greenhouse", "lever")]   # those went to Instinct above; do not double-stage
    d = None
    if rest:
        from task_ids import allocate_task_ids
        n = allocate_task_ids(1)[0]
        stamp = dt.datetime.now().strftime("%m%d-%H%M")
        d = HOME / f"T-{n}-source-roles-ats-sweep-{stamp}"
        (d / "evidence").mkdir(parents=True)
        with open(d / "evidence" / "roles.tsv", "w", newline="") as fh:
            w = csv.writer(fh, delimiter="\t", lineterminator="\n"); w.writerow(["company", "title", "location", "url", "source"])
            for r in rest: w.writerow([r["company"], r["title"], r["location"], r["url"], r["source"]])
        (d / "RESULT.md").write_text(f"STATUS: SUCCESS\n\nATS board sweep {stamp}: {total} postings, {len(roles)} candidates, {len(good)} apply_guard-clean roles ({len(rest)} for headless or Dots here, the rest to Instinct). Script-only, no apply.\n")
    res = a.maybe_stage(Q, log=lambda *x: print("LOG", *x), force=True)
    print(f"ats_board_sweep: folder={d.name if d else None} stager={res.get('action')} {res.get('reason')} ids={','.join(res.get('staged', []))}")
    return 0
if __name__ == "__main__":
    sys.exit(main())
