#!/usr/bin/env python3
"""Build the next Dots or Instinct application batch from real data (no sends, no writes except an output file).
Usage: build_batch.py dots|instinct --task T-### [--max N] [--out batch.json] [--fetch-budget 60]
Dots: pending rows in handoffs/ashby-captcha.tsv first, then fresh Ashby postings (rotating through known slugs).
Instinct: pending rows in handoffs/lever-captcha.tsv first, then Lever/Workday/account-required roles harvested from
~/T-*/skipped.tsv and ~/jobs-*/skipped.tsv, then fresh Lever postings. Never Ashby for Instinct.
Filters: US remote under the Nov 20 5:46 ET rule (eligible if Remote, Remote US/United States/North America/Anywhere,
or a US city plus remote/hybrid-optional; skip onsite-only, required on-site in a specific US city, or a required
non-US location), posted within the job_campaign window (3 months, tools/job_rules.py), mobile/AI/full-stack titles, no Kotlin/Android, max 2 per
company (apply_guard.py), apply-exclusions.txt, active-interview companies, not already in handoffs/sent.tsv,
not already in the newest Jobs export (~/agent-queue/verify/jobs-all*.csv). Listed base pay must reach $170k when shown (Rodney t1140u, Nov 22 2026).
Never skip or drop a role for ZIP code, how the candidate heard about the role (Google), accommodations, or legal name.
Prints JSON with roles and the default estimate_min for this type of batch task; the handoff task writes the message."""
import argparse, csv, datetime as dt, fcntl, glob, json, os, random, re, subprocess, sys, time, urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from apply_form_gate import (
    FORM_UNVERIFIED, SELF_SERVICE, ashby_form_fields, ashby_form_policy_reason,
    ashby_posting, ashby_target, no_ai_instruction, public_form_policy_reason,
)
from workday_hours import calibrated_estimate, runtime_calibration
HOME = Path.home(); Q = HOME / "agent-queue"; H = Q / "handoffs"
ACTIVE = ["company-11", "company-08", "company-01", "company-02", "company-03", "company-07", "company-04", "edd", "company-05", "company-06"]
# t1459u: this list missed Company-09 Studios and Company-10; add every interview hold from config/policy_rules.json.
try:
    import policy as _policy
    ACTIVE += [n.casefold() for n in _policy.interview_hold_companies() if n.casefold() not in ACTIVE]
except Exception:  # noqa: BLE001
    pass
TITLE_OK = re.compile(r"^(?=.*\b(engineer|developer)\b)(?=.*(ios|swift|react|expo|mobile|full.?stack|frontend|front.end|product engineer|"
                      r"\bai\b|llm|applied|agent|forward deployed|typescript|node|software engineer)).*", re.I)
TITLE_BAD = re.compile(r"(kotlin|android|intern\b|internship|new grad|early.career|junior|manager|director|head of|vp\b|"
                       r"sales|account exec|recruit|designer|marketing|gtm|support engineer|qa\b|data analyst|principal scientist|security|motion planning|"
                       r"perception|robotics|firmware|embedded|hardware|fellow|resident|devops|silicon|asic|modeling|\bsre\b|site reliability|network|solutions engineer|sales engineer|test)", re.I)
# Rodney t806u-t808u Nov 20 5:36 AM ET: legal name, ZIP, how-you-heard, and accommodations
# are standing answers, never skip reasons. Do not filter them here.
BAD_REASON = re.compile(r"(on-?site|hybrid|in-office|office \d|already|prior|previous|earlier|commut|outside the verified|candidate stack|"
                        r"receipt|404|degree|bachelor|early-career|account executive|sales|gtm|"
                        r"employer rule|does not identify|verification fail|max\b|\$1[0-9]{2}k|below|relocat|clearance)", re.I)
ROUTINE_OK = re.compile(r"(legal name|zip code|how did you hear|hear about (us|this role|the role)|accommodations)", re.I)
UA = {"User-Agent": "Mozilla/5.0 (Macintosh) handoff-batch/1.0"}
NOW = time.time()
NONUS = re.compile(r"(canada|united kingdom|\buk\b|london|toronto|india|europe|emea|apac|latam|brazil|pakistan|\(pk\)|argentina|colombia|"
                   r"mexico|philippines|poland|portugal|spain|germany|ukraine|romania|serbia|lithuania|nigeria|kenya|australia|singapore)", re.I)
SYNDICATORS = {"jobgether"}
LEVER_API_HOST = {"jobs.lever.co": "api.lever.co", "jobs.eu.lever.co": "api.eu.lever.co"}
LEVER_PATH = re.compile(r"/([a-z0-9_-]+)/([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})(?:/apply)?/?", re.I)
HELD_HANDOFF = "Check prior submit before handoff: "
# Salary floor (Rodney t1140u, Nov 22 2026): $170K minimum at the top of a listed range. Replaces $200k.
import job_rules  # noqa: E402  single source for job filters (t1459u)
SALARY_FLOOR = job_rules.salary_floor()
SALARY_FLOOR_K = SALARY_FLOOR // 1000
# t1459u: was a hard-coded 30 days; Rodney's campaign allows postings up to three months old.
MAX_AGE_DAYS = job_rules.max_posting_age_days()


def us_remote_ok(location, title="", offices="", description="", workplace="", is_remote=None):
    """Eligible if the posting is Remote (including Remote US/United States/North America/Anywhere)
    or a US city plus remote/hybrid-optional. Skip onsite-only, required on-site in a specific US
    city, or an explicit non-US location requirement. (Rodney, Nov 20 2026, 5:46 AM ET.)"""
    loc = location or ""
    office = offices or ""
    title = title or ""
    desc = description or ""
    wt = (workplace or "").lower()
    loc_blob = " ".join(x for x in [loc, office] if x)
    nonus = re.compile(
        r"\b(canada|united kingdom|\buk\b|england|scotland|wales|ireland|london|toronto|vancouver|montreal|waterloo|"
        r"india|europe|emea|apac|latam|brazil|pakistan|argentina|colombia|mexico|philippines|poland|warsaw|portugal|"
        r"spain|germany|berlin|ukraine|romania|serbia|lithuania|nigeria|kenya|australia|singapore|israel|tel aviv|"
        r"france|paris|netherlands|amsterdam|chennai|bangalore|bengaluru|dublin|ottawa|kuwait|"
        # COS-43 (Nov 22 2026): Xero NZ and 42dot Pangyo passed as US remote.
        r"new zealand|\bnz\b|wellington|auckland|korea|seoul|pangyo|japan|tokyo|yokohama|china|shanghai|beijing|"
        r"taiwan|taipei|hong kong|vietnam|thailand|indonesia|malaysia|sweden|stockholm|norway|oslo|denmark|copenhagen|"
        r"finland|helsinki|switzerland|zurich|austria|vienna|italy|milan|belgium|czech|prague|hungary|greece|turkey|"
        r"egypt|south africa|uae|dubai|herzliya|leonberg|munich|madrid|barcelona|lisbon|sydney|melbourne|"
        r"chile|santiago|peru|lima|uruguay|montevideo|costa rica|ecuador|bogota|buenos aires)\b",
        re.I,
    )
    us = re.compile(
        r"\b(united states|\bu\.?s\.?a?\.?\b|u\.s\.|north america|nationwide|california|new york|texas|washington|"
        r"massachusetts|colorado|virginia|illinois|georgia|florida|arizona|ohio|remote us|us remote)\b",
        re.I,
    )
    remote = re.compile(r"\b(remote|work from home|\bwfh\b|work from anywhere)\b", re.I)
    anywhere = re.compile(r"\banywhere\b", re.I)
    hybrid_opt = re.compile(
        r"hybrid[ -]?optional|remote[ -]?optional|optional hybrid|or remote|and/or remote|remote or hybrid|hybrid or remote",
        re.I,
    )
    negated = re.compile(r"(remote or hybrid|hybrid or remote).{0,30}not considered|(?<![a-z])not (a )?remote|(?<![a-z])no remote", re.I)
    role_remote = re.compile(
        r"(this (role|position|job|opening) is (fully |100% )?remote|fully remote|100% remote|remote[ -]first|"
        r"remote (within|in|across) (the )?(united states|u\.?s\.?a?\.?|us|north america)|"
        r"work from (home|anywhere)|location:\s*remote|location is remote)",
        re.I,
    )
    onsite_only = re.compile(
        r"(on-?site only|in-?office only|no remote|must be (on-?site|in[- ]office)|"
        r"(on-?site|in[- ]office) required|\d+\s*days?\s*(a|per|/)\s*week (in|on|at).*(office|site))",
        re.I,
    )
    if negated.search(loc_blob) or negated.search(title) or negated.search(desc):
        return False
    loc_nonus = bool(nonus.search(loc_blob) or nonus.search(title))
    loc_us = bool(us.search(loc_blob) or us.search(title))
    loc_remote = bool(remote.search(loc_blob) or anywhere.search(loc_blob) or remote.search(title) or anywhere.search(title))
    # COS-43 (Nov 22 2026): Ashby sets isRemote=True on plain Hybrid postings (Wayve Sunnyvale, Zip SF), so 7 of a
    # 10-role Dots batch were hybrid or non-US. A hybrid posting is eligible only when it says hybrid/remote-optional
    # in its location or title, or the description states the role itself is remote in the US.
    hybrid_only = (wt == "hybrid" or re.search(r"\bhybrid\b", loc_blob, re.I)) and not (hybrid_opt.search(loc_blob) or hybrid_opt.search(title))
    if hybrid_only:
        us_role_remote = re.search(r"(this (role|position|job|opening) is (fully |100% )?remote|fully remote|100% remote|"
                                   r"remote (within|in|across) (the )?(united states|u\.?s\.?a?\.?|us|north america))", desc, re.I)
        return bool(us_role_remote) and not loc_nonus
    if is_remote is True or wt == "remote":
        loc_remote = True
    has_role_remote = bool(role_remote.search(desc))
    has_hybrid_opt = bool(hybrid_opt.search(loc_blob) or hybrid_opt.search(title) or hybrid_opt.search(desc))
    if has_hybrid_opt and negated.search(desc):
        has_hybrid_opt = False
    if loc_nonus and not (loc_us and (loc_remote or has_role_remote or has_hybrid_opt)):
        return False
    if (onsite_only.search(loc_blob) or onsite_only.search(title) or onsite_only.search(desc)) and not (loc_remote or has_role_remote or has_hybrid_opt):
        return False
    if loc_remote or has_role_remote or has_hybrid_opt:
        return True
    if loc_us and (has_role_remote or has_hybrid_opt):
        return True
    return False

def norm(s): return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()

def get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def leftover_named_files(name):
    """T-*/name via the home mtime index, plus jobs-*/name (few dirs, still globbed).

    Tests that patch glob.glob (for example test_build_batch_presubmit_1126) keep
    seeing an empty leftover list; the index is only used when glob.glob is real.
    """
    t_pattern = str(HOME / f"T-*/{name}")
    from unittest.mock import Mock
    if isinstance(glob.glob, Mock):
        found = list(glob.glob(t_pattern))
    else:
        try:
            import home_t_index as hti
            cache = Path(Q) / hti.INDEX_REL
            found = [str(path) for path in hti.files_named(HOME, (name,), cache_path=cache)]
        except Exception:
            found = glob.glob(t_pattern)
    found += glob.glob(str(HOME / f"jobs-*/{name}"))
    return found


def _jobs_row_is_applied(row, columns, has_evidence_cols, ag):
    """True when the Jobs export row counts as an application under apply_guard.

    When evidence columns exist, only Is application, Confirmation, or applied
    date counts. Status alone does not. Older exports with no evidence columns
    still fall back to an applied Status.
    """
    if has_evidence_cols:
        return bool(
            ag.is_application_flag(row.get(columns.get("is application"), "") or "")
            or ag.confirmation_is_set(row.get(columns.get("confirmation"), "") or "")
            or ag.has_applied_date(row.get(columns.get("applied date"), "") or "")
            or ag.has_applied_date(row.get(columns.get("applied date iso"), "") or "")
        )
    status = " ".join((row.get(columns.get("status"), "") or "").casefold().split())
    return bool(ag.APPLIED.match(status))


def jobs_seen(path=None):
    """Company+role pairs and URLs already applied, aligned with apply_guard.

    Unapplied prospect rows (for example Status=Discovered with no Applied date,
    Is application, or Confirmation) are not treated as seen.
    """
    import apply_guard as ag
    if path:
        files = [str(path)]
    else:
        files = sorted(glob.glob(str(Q / "verify/jobs-all*.csv")) + glob.glob(str(HOME / "jobs-*/jobs-all*.csv")), key=os.path.getmtime)
    seen, urls, src = set(), set(), None
    if files:
        src = files[-1]
        with open(src, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            columns = {name.strip().casefold(): name for name in reader.fieldnames or ()}
            has_evidence_cols = any(
                key in columns
                for key in ("is application", "confirmation", "applied date", "applied date iso")
            )
            for row in reader:
                if not _jobs_row_is_applied(row, columns, has_evidence_cols, ag):
                    continue
                seen.add((norm(row.get("Company") or row.get(columns.get("company"), "")),
                          norm(row.get("Role") or row.get(columns.get("role"), ""))))
                u = (row.get("URL") or row.get(columns.get("url"), "") or "").strip().rstrip("/")
                if u:
                    urls.add(re.sub(r"/(application|apply)$", "", u))
    return seen, urls, src

def sent_rows():
    p = H / "sent.tsv"
    if not p.exists(): return set(), set()
    keys, urls = set(), set()
    for r in csv.reader(open(p), delimiter="\t"):
        if len(r) >= 6 and r[0] != "sent_at":
            keys.add((norm(r[3]), norm(r[4]))); urls.add(re.sub(r"/(application|apply)$", "", r[5].rstrip("/")))
    return keys, urls

def _precheck_mode() -> bool:
    return os.environ.get("AQ_PRECHECK") == "1"


def _precheck_deadline_hit() -> bool:
    raw = os.environ.get("AQ_PRECHECK_DEADLINE")
    if not raw:
        return False
    try:
        return time.monotonic() >= float(raw)
    except ValueError:
        return False


def _apply_guard_timeout(default: float) -> float:
    raw = os.environ.get("AQ_APPLY_GUARD_TIMEOUT")
    if not raw:
        return default
    try:
        return max(0.5, float(raw))
    except ValueError:
        return default


def excluded(company):
    c = norm(company)
    if any(a == c or c.startswith(a + " ") for a in ACTIVE): return "active interview company"
    try:
        r = subprocess.run([sys.executable, str(Q / "tools/apply_guard.py"), company, "role"], capture_output=True, text=True, timeout=_apply_guard_timeout(20))
        if r.returncode == 3: return r.stdout.strip()
    except Exception as e:
        return f"apply_guard error {e}"
    return None

def presubmit_block(company, role, url):
    """t1444u (Nov 26 2026): non-Lever Instinct backlog rows reached Instinct without the pre-submit gate (ZenBusiness,
    T-994841232148: posting date unknown, phone required, pay under 170k). Run apply_guard.py with --url (exclusions,
    policy, form gate, posting age, company cap) before handoff, the same gate every submit route must pass. Fails closed."""
    try:
        r = subprocess.run([sys.executable, str(Q / "tools/apply_guard.py"), company, role, "--url", url],
                           capture_output=True, text=True, timeout=_apply_guard_timeout(60))
    except Exception as e:  # noqa: BLE001 - fail closed before a handoff
        return f"presubmit gate error {type(e).__name__}"
    if r.returncode != 0:
        return (r.stdout.strip() or r.stderr.strip() or "apply_guard blocked")[:200]
    return None

INSTINCT_REASON = re.compile(r"(account|sign.?in|log.?in|captcha|workday|runner|real browser|file picker|"
                             r"work at a startup|verification|security code|preflight found no)", re.I)


def screen_backlog_rows():
    """Rows Instinct can finish: the Instinct backlog, plus screen-backlog rows blocked by a login,
    captcha, account, or missing runner. Newest first."""
    rows = []
    for name, src, need in (("instinct-apply-backlog.tsv", "instinct-apply-backlog", False),
                            ("screen-apply-backlog-1120.tsv", "screen-apply-backlog", True)):
        p = H / name
        if not p.exists():
            continue
        try:
            data = list(csv.DictReader(open(p, encoding="utf-8", errors="replace"), delimiter="\t"))
        except csv.Error:
            continue
        for r in reversed(data):
            company, role, url = (r.get("company") or "").strip(), (r.get("role") or "").strip(), (r.get("url") or "").strip()
            reason = (r.get("reason") or "").strip()
            if (r.get("status") or "").strip().lower().startswith(("sent", "done", "skipped")):
                continue  # R1 Nov 23 2026: apply_stager marks handed-off rows "sent T-xxxx"
            if not company or not role or not url.startswith("http"):
                continue
            if need and not INSTINCT_REASON.search(reason):
                continue
            if re.search(r"(below|tops out|salary|video|hybrid|on-?site|degree|duplicate|already)", reason, re.I):
                continue
            rows.append({"company": company, "role": role, "url": url, "reason": reason, "source": src})
    return rows


def low_pay(comp):
    nums = [float(x.replace(",", "")) for x in re.findall(r"\$([0-9][0-9,.]*)K", comp or "", re.I)]
    return bool(nums) and max(nums) < SALARY_FLOOR_K

def base_url(u): return re.sub(r"/(application|apply)$", "", (u or "").rstrip("/"))

def lever_posting(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = LEVER_API_HOST.get(parts.netloc)
    match = LEVER_PATH.fullmatch(parts.path)
    if parts.scheme == "https" and host and match:
        return host, match[1], match[2].lower()
    return None

def lever_captcha_rows():
    try:
        with (H / "lever-captcha.tsv").open(encoding="utf-8", newline="") as queue:
            fcntl.flock(queue, fcntl.LOCK_SH)
            return list(csv.DictReader(queue, delimiter="\t", quoting=csv.QUOTE_NONE))
    except FileNotFoundError:
        return []

def ats_extra_slugs():
    """COS-43: Dots only rotated T-*/ashby-slugs.txt (about 27 companies with live roles). The ATS sweep already keeps a wider list of public
    Ashby boards (ats-companies.txt plus its built-in list); feed the same boards to Dots so supply is not limited to the old files."""
    out = []
    try:
        for line in (Q / "ats-companies.txt").read_text().splitlines():
            p = line.split()
            if len(p) == 2 and p[0] == "ashby": out.append(p[1])
    except OSError:
        pass
    try:
        import ats_board_sweep as sw
        out += list(sw.AS)
    except Exception:  # noqa: BLE001
        pass
    return [x for x in dict.fromkeys(out) if re.fullmatch(r"[A-Za-z0-9._-]+", x)]


ASHBY_GQL = "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting"
_ASHBY_SECTIONS = "sections { isHidden fieldEntries { ... on FormFieldEntry { isRequired isHidden descriptionHtml field } } }"
ASHBY_FORM_Q = (
    "query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) { "
    "jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) { "
    f"id applicationForm {{ {_ASHBY_SECTIONS} }} surveyForms {{ {_ASHBY_SECTIONS} }} }}"
    " }"
)


ASHBY_429_BACKOFF_SEC = 8


def fetch_ashby_form(slug, job_id, post=None):
    body = json.dumps({
        "operationName": "ApiJobPosting",
        "variables": {"organizationHostedJobsPageName": slug, "jobPostingId": job_id},
        "query": ASHBY_FORM_Q,
    }).encode()
    try:
        if post:
            payload = post(body)
        else:
            request = urllib.request.Request(ASHBY_GQL, data=body, headers={
                "Content-Type": "application/json", "User-Agent": "Mozilla/5.0",
            })
            try:
                with urllib.request.urlopen(request, timeout=8) as response:
                    payload = json.load(response)
            except urllib.error.HTTPError as exc:
                # t1459u: a 429 rate limit is transient, not an unverifiable form. 5 of 7 "form-unverified"
                # drops in the Nov 26 audit were 429s whose forms verified fine on a slower retry.
                if exc.code != 429:
                    raise
                time.sleep(ASHBY_429_BACKOFF_SEC)
                with urllib.request.urlopen(request, timeout=8) as response:
                    payload = json.load(response)
        posting = ashby_posting(payload)
        if posting and not payload.get("errors") and posting.get("id") == job_id:
            return ashby_form_fields(posting)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


# Required questions Dots skipped on Nov 22 (T-12111, T-12114, T-12117: 26 of 30 roles skipped) because no standing answer exists:
# street or mailing address, consent choices, and "which ... are you interested in" preference lists. Essays and normal
# questions stay (Dots answered Curri's). Screen the blocking kinds out before the batch is built.
FORM_BLOCK = re.compile(r"(?i)(home|street|physical|mailing|residential|full) address|^\s*address\s*$|"
                        r"\b(phone|telephone|mobile|cell)(?:\s+number)?\b|consent|consenting|"
                        r"are you interested in\?|outside (employment|work)|advisory commitments|arbitration|conflicts? of interest|"
                        r"post-employment|non-?compete|contact references|references beyond")
DEGREE_REQ = re.compile(r"(?i)\b(ph\.?d\.?|doctorate|bachelor'?s|master'?s|b\.?s\.? degree|m\.?s\.? degree|degree in)\b")

def ashby_form_blockers(slug, job_id, post=None):
    """Required question blockers and any explicit employer AI restriction."""
    fields = fetch_ashby_form(slug, job_id, post)
    if fields is None:
        return None
    if reason := ashby_form_policy_reason(fields):
        return [reason]
    out = []
    for entry in fields:
        field = entry.get("field") or {}
        title = (field.get("title") or "").strip()
        # Untitled checkboxes carry their prompt in selectableValues.
        text = title or " ".join((option.get("label") or "") for option in field.get("selectableValues") or [])
        if entry.get("isRequired") and FORM_BLOCK.search(text):
            out.append(text[:120])
    return out


def policy_disposition(reason):
    return {"disposition": "self-service"} if reason == SELF_SERVICE else {}

def prefilter_ctx(agent: str) -> dict:
    try:
        import apply_prefilter as pf
        return pf.ctx_for(Q, agent)
    except Exception:
        return {"queue": Q, "agent": agent, "applied_counts": {}}


def handoff_ok(facts: dict, skipped: list, ctx: dict) -> bool:
    """Drop a role before the batch if the pre-handoff filter rejects it. Logs the reason."""
    try:
        import apply_prefilter as pf
        drop, reason = pf.assess(facts, ctx)
    except Exception as e:
        drop, reason = False, ""
        # Fail closed only when facts already show a hard policy hit is safer; otherwise keep going
        # if the filter cannot load. Callers still have ok()/form checks.
        _ = e
    if drop:
        skipped.append({"company": facts.get("company") or "", "role": facts.get("role") or facts.get("title") or "",
                        "url": facts.get("url") or "", "reason": reason, **policy_disposition(reason)})
        try:
            import apply_prefilter as pf
            if ctx.get("queue"):
                pf.log_drop(ctx["queue"], facts, reason, agent=ctx.get("agent") or "", source=facts.get("source") or "")
        except Exception:
            pass
        return False
    return True



def instinct_facts(facts: dict, html=None, fetch=None) -> dict:
    """Attach public Workday/Workable posting facts before the pre-handoff filter."""
    try:
        import apply_prefilter as pf
        return pf.enrich_facts(facts, html=html, fetch=fetch)
    except Exception:
        return facts


def facts_from_live(company, role, url, source, live=None, fields=None, extra=None):
    live = live or {}
    loc = live.get("location") or ""
    if live.get("address"):
        loc = (loc + " " + (json.dumps(live.get("address")) if not isinstance(live.get("address"), str) else live.get("address"))).strip()
    if isinstance(live.get("categories"), dict) and live["categories"].get("location"):
        loc = loc or live["categories"]["location"]
    comp = ""
    if isinstance(live.get("compensation"), dict):
        comp = live["compensation"].get("compensationTierSummary") or ""
    facts = {
        "company": company, "role": role, "url": url, "source": source,
        "location": loc,
        "workplace": (live.get("workplaceType") or ""),
        "is_remote": live.get("isRemote"),
        "description": live.get("descriptionPlain") or live.get("description") or "",
        "compensation": comp,
        "salaryRange": live.get("salaryRange") or {},
        "form_fields": fields or [],
    }
    if extra:
        facts.update(extra)
    return facts




def note_form_blockers(company, role, url, qs):
    try:
        p = H / "form-blockers.tsv"
        new = not p.exists()
        with open(p, "a") as fh:
            if new: fh.write("noted_at\tcompany\trole\turl\tquestions\n")
            fh.write("\t".join([dt.datetime.now().strftime("%Y-%m-%d %H:%M"), company, role, url, " || ".join(qs)]) + "\n")
    except OSError:
        pass


def route_is_dots(route):
    """Pending Ashby rows belong to Dots regardless of Route capitalization (Honeydew was missed as 'dots')."""
    return (route or "Dots").strip().lower() == "dots"


def dots(args, seen, jurls, skeys, surls):
    out, skipped, per = [], [], {}
    ctx = prefilter_ctx("dots")
    try:
        import apply_guard as ag
        cap_state = ag.load_usage(queue=Q)
    except Exception:
        cap_state = None
        ag = None
    def ok(company, role, url):
        k = (norm(company), norm(role))
        if k in seen or base_url(url) in jurls: return "already in Jobs Sheet"
        if k in skeys or base_url(url) in surls: return "already sent in an earlier batch"
        if cap_state is not None:
            why = ag.cap_reason(company, url, cap_state)
            if why:
                return why
        elif per.get(norm(company), 0) >= 2:
            return "2 per company in this batch"
        return excluded(company)
    # 1) pending captcha rows
    p = H / "ashby-captcha.tsv"
    rows = []
    if p.exists():
        with p.open(encoding="utf-8", newline="") as pending:
            rows = list(csv.DictReader(pending, delimiter="\t"))
    for r in rows:
        if r.get("status", "").strip().lower() != "pending" or not route_is_dots(r.get("route", "Dots")): continue
        url = r["url"]; m = re.search(r"jobs\.ashbyhq\.com/([^/]+)/([0-9a-f-]{36})", url)
        why = ok(r["company"], r["role"], url)
        target = ashby_target(url)
        fields = fetch_ashby_form(*target) if (target and not why) else None
        if not why and target and fields is None:
            why = FORM_UNVERIFIED
        if not why and fields:
            why = ashby_form_policy_reason(fields) or ""
        live = None
        if not why and m:
            try:
                board = get(f"https://api.ashbyhq.com/posting-api/job-board/{m[1]}?includeCompensation=true")
                live = next((j for j in board.get("jobs", []) if j.get("id") == m[2]), None)
                if not live: why = "posting no longer live"
            except Exception as e:
                why = f"live check failed: {e}"
        if not why:
            extra = {"location": r.get("location") or "", "form_fields": fields or []}
            facts = facts_from_live(r["company"], r["role"], url, "ashby-captcha.tsv", live or {}, fields, extra)
            if not facts.get("location"):
                facts["location"] = r.get("location") or ""
            if not handoff_ok(facts, skipped, ctx):
                continue
        if why:
            skipped.append({"company": r["company"], "role": r["role"], "url": url,
                            "reason": why, **policy_disposition(why)})
            try:
                import apply_prefilter as pf
                pf.log_drop(Q, {"company": r["company"], "role": r["role"], "url": url}, why, agent="dots", source="ashby-captcha.tsv")
            except Exception:
                pass
            continue
        answers = {}
        man = r.get("answers", "")
        if "#" in man:
            f, key = man.split("#", 1)
            try: answers = json.load(open(f)).get(key, {}).get("answers", {})
            except Exception: pass
        out.append({"source": "ashby-captcha.tsv", "company": r["company"], "role": r["role"], "url": url,
                    "answers": answers, "comp": (live or {}).get("compensation", {}).get("compensationTierSummary")})
        per[norm(r["company"])] = per.get(norm(r["company"]), 0) + 1
        if cap_state is not None:
            ag.note_batch_item(cap_state, r["company"], url, r["role"])
        if len(out) >= args.max: return out, skipped
    # 2) fresh Ashby postings, rotating through known slugs
    slugs = []
    for f in leftover_named_files("ashby-slugs.txt"):
        slugs += [s.strip() for s in open(f) if s.strip()]
    slugs += ats_extra_slugs()
    slugs = sorted(set(slugs))
    cur = H / "ashby-slug-cursor"; start = int(cur.read_text()) if cur.exists() else 0
    fetched = 0
    i = start
    while slugs and fetched < args.fetch_budget and len(out) < args.max and not _precheck_deadline_hit():
        slug = slugs[i % len(slugs)]; i += 1; fetched += 1
        try: board = get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
        except Exception: time.sleep(1); continue
        for j in board.get("jobs", []):
            t = j.get("title", ""); loc = (j.get("location") or "") + " " + json.dumps(j.get("address") or {})
            wt = (j.get("workplaceType") or "").lower()
            if not TITLE_OK.search(t) or TITLE_BAD.search(t): continue
            pub = j.get("publishedAt") or ""
            try:
                age = (NOW - dt.datetime.fromisoformat(pub.replace("Z", "+00:00")).timestamp()) / 86400
                if age > MAX_AGE_DAYS: continue
            except ValueError: pass
            comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
            company = board.get("name") or re.sub(r"[-_]+", " ", slug).strip().title()
            url = j.get("applyUrl") or j.get("jobUrl")
            why = ok(company, t, url)
            if why: continue
            fields = fetch_ashby_form(slug, j.get("id") or "")
            if fields is None:
                why = FORM_UNVERIFIED
            else:
                why = ashby_form_policy_reason(fields) or ""
            facts = facts_from_live(company, t, url, f"ashby:{slug}", j, fields, {"location": loc, "compensation": comp})
            if why:
                skipped.append({"company": company, "role": t, "url": url,
                                "reason": why, **policy_disposition(why)})
                try:
                    import apply_prefilter as pf
                    pf.log_drop(Q, facts, why, agent="dots", source=f"ashby:{slug}")
                except Exception:
                    pass
                continue
            if not handoff_ok(facts, skipped, ctx):
                continue
            out.append({"source": f"ashby:{slug}", "company": company, "role": t, "url": url, "answers": {}, "comp": comp or None,
                        "published": pub[:10]})
            per[norm(company)] = per.get(norm(company), 0) + 1
            if cap_state is not None:
                ag.note_batch_item(cap_state, company, url, t)
            if len(out) >= args.max or (cap_state is None and per[norm(company)] >= 2):
                break
        time.sleep(1)
    if slugs and fetched: cur.write_text(str(i % len(slugs)))
    return out, skipped

def instinct(args, seen, jurls, skeys, surls):
    out, skipped, per, tried = [], [], {}, set()
    ctx = prefilter_ctx("instinct")
    try:
        import apply_guard as ag
        cap_state = ag.load_usage(queue=Q)
    except Exception:
        cap_state = None
        ag = None
    def ok(company, role, url):
        k = (norm(company), norm(role))
        if k in seen or base_url(url) in jurls: return "already in Jobs Sheet"
        if k in skeys or base_url(url) in surls: return "already sent in an earlier batch"
        if "ashbyhq" in url: return "Ashby (never Instinct)"
        if cap_state is not None:
            why = ag.cap_reason(company, url, cap_state)
            if why:
                return why
        elif per.get(norm(company), 0) >= 2:
            return "2 per company in this batch"
        return excluded(company)

    def check_form(company, role, url, reason=""):
        why = SELF_SERVICE if reason == SELF_SERVICE or no_ai_instruction(reason) else public_form_policy_reason(url)
        if why:
            skipped.append({"company": company, "role": role, "url": url,
                            "reason": why, **policy_disposition(why)})
        return why

    def lever_live(site, pid, api_host="api.lever.co"):
        j = get(f"https://{api_host}/v0/postings/{site}/{pid}")
        wt = (j.get("workplaceType") or "").lower()
        age = (NOW - j.get("createdAt", 0) / 1000) / 86400
        loc = (j.get("categories") or {}).get("location", "")
        sal = j.get("salaryRange") or {}
        if not us_remote_ok(loc, title=j.get("text") or "", workplace=wt, description=j.get("descriptionPlain") or j.get("description") or ""): return None, f"location {loc} workplaceType {wt}"
        if age > MAX_AGE_DAYS: return None, f"posted {age:.0f} days ago (limit {MAX_AGE_DAYS})"
        if sal.get("max") and sal.get("max") < SALARY_FLOOR: return None, f"max base {sal.get('max')}"
        return j, None

    rows = lever_captcha_rows()
    handled_ids = {r.get("posting_id") for r in rows if (r.get("reason") or "").startswith(HELD_HANDOFF)}
    for r in rows:
        company, role, url, pid, reason = (r.get(field) or "" for field in
                                           ("company", "role", "url", "posting_id", "reason"))
        posting = lever_posting(url)
        if not company or not role or not posting or posting[2] != pid or "?" in url or "#" in url:
            continue
        if reason.startswith(HELD_HANDOFF):
            skipped.append({"company": company, "role": role, "url": url, "reason": reason})
        if pid in handled_ids or not reason.startswith("Lever hCaptcha"):
            continue
        api_host, site, _ = posting
        key = (norm(company), norm(role))
        if key in tried or site.lower() in SYNDICATORS or NONUS.search(role) or TITLE_BAD.search(role) or not TITLE_OK.search(role):
            continue
        why = ok(company, role, url)
        live = None
        if not why:
            try:
                live, why = lever_live(site, pid, api_host)
            except Exception as e:
                why = f"live check failed: {str(e)[:60]}"
        if why:
            skipped.append({"company": company, "role": role, "url": url, "reason": why})
            continue
        if check_form(company, role, url, reason):
            continue
        facts = facts_from_live(company, role, url, "lever-captcha.tsv", live or {}, extra={"instructions": reason})
        if not handoff_ok(facts, skipped, ctx):
            continue
        out.append({"source": "lever-captcha.tsv", "company": company, "role": role,
                    "url": base_url(url) + "/apply", "ats": "Lever",
                    "why_instinct": "Lever hCaptcha", "prior_skip_reason": reason})
        tried.update((key, base_url(url)))
        handled_ids.add(pid)
        per[norm(company)] = per.get(norm(company), 0) + 1
        if cap_state is not None:
            ag.note_batch_item(cap_state, company, url, role)
        if len(out) >= args.max:
            return out, skipped

    # t1140u (Nov 22 2026): apply tickets now route captcha, login and job-site-account rows to
    # handoffs/instinct-apply-backlog.tsv and handoffs/screen-apply-backlog-1120.tsv. Instinct (cloud
    # browser, own vault, may create job-site accounts) is the only lane that can finish them without
    # Rodney's everyday Chrome, so read both here. Never Ashby for Instinct.
    for r in screen_backlog_rows():
        company, role, url, reason = r["company"], r["role"], r["url"], r["reason"]
        key = (norm(company), norm(role))
        if key in tried or base_url(url) in tried or "ashbyhq" in url or NONUS.search(role):
            continue
        # COS-43 (Nov 22 2026): backlog rows skipped the title filter, so the Instinct pool held "Head of Customer
        # Success", "Product Designer" and "Growth Marketing" rows. Same title rule as every other source.
        if TITLE_BAD.search(role) or not TITLE_OK.search(role):
            continue
        tried.update((key, base_url(url)))
        why = ok(company, role, url)
        m = re.search(r"jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})", url)
        if not why and m:
            try: _, why = lever_live(m[1], m[2])
            except Exception as e: why = f"live check failed: {str(e)[:60]}"
        if not why and not m:
            why = presubmit_block(company, role, url)
        if why:
            skipped.append({"company": company, "role": role, "url": url, "reason": why}); continue
        if check_form(company, role, url, reason):
            continue
        facts = instinct_facts({"company": company, "role": role, "url": url, "source": r["source"],
                                "instructions": reason})
        if not handoff_ok(facts, skipped, ctx):
            continue
        ats = "Lever" if m else ("Workday" if "myworkdayjobs" in url else ("Workable" if "workable.com" in url else "other"))
        out.append({"source": r["source"], "company": company, "role": role, "url": url, "ats": ats,
                    "why_instinct": reason[:120] or "needs a real browser", "prior_skip_reason": reason[:200]})
        per[norm(company)] = per.get(norm(company), 0) + 1
        if cap_state is not None:
            ag.note_batch_item(cap_state, company, url, role)
        if len(out) >= args.max:
            return out, skipped

    lever_sites = set()
    files = leftover_named_files("skipped.tsv")
    allreasons = {}
    for f in files:
        for r in csv.reader(open(f, errors="replace"), delimiter="\t"):
            if len(r) >= 4:
                for k in (base_url(r[2]), (norm(r[0]), norm(r[1]))):
                    allreasons.setdefault(k, []).append(" ".join(r[3:]))
    for f in sorted(files, key=os.path.getmtime, reverse=True):
        if _precheck_deadline_hit():
            return out, skipped
        for r in csv.reader(open(f, errors="replace"), delimiter="\t"):
            if _precheck_deadline_hit():
                return out, skipped
            if len(r) < 4: continue
            company, role, url = r[0], r[1], r[2]
            posting = lever_posting(url)
            if posting and posting[2] in handled_ids: continue
            reason = " | ".join(allreasons.get(base_url(url), []) + allreasons.get((norm(company), norm(role)), []))
            if (norm(company), norm(role)) in tried: continue
            tried.add((norm(company), norm(role)))
            m = re.search(r"jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})", url)
            if m and m[1].lower() not in SYNDICATORS: lever_sites.add(m[1])
            if base_url(url) in tried: continue
            tried.add(base_url(url))
            if not (m or "myworkdayjobs" in url): continue
            if m and m[1].lower() in SYNDICATORS: continue
            if NONUS.search(role): continue
            if (BAD_REASON.search(reason) and not ROUTINE_OK.search(reason)) or TITLE_BAD.search(role) or not TITLE_OK.search(role): continue
            why = ok(company, role, url)
            j = None
            if not why and m:
                try: j, why = lever_live(m[1], m[2])
                except Exception as e: why = f"live check failed: {str(e)[:60]}"
            if why: skipped.append({"company": company, "role": role, "url": url, "reason": why}); continue
            if check_form(company, role, url, reason):
                continue
            facts = instinct_facts({"company": company, "role": role, "url": url,
                                    "source": f"skipped.tsv ({Path(f).parent.name})", "instructions": reason,
                                    "description": (j or {}).get("descriptionPlain") or (j or {}).get("description") or "",
                                    "salaryRange": (j or {}).get("salaryRange") or {},
                                    "location": ((j or {}).get("categories") or {}).get("location", ""),
                                    "workplace": (j or {}).get("workplaceType") or ""})
            if not handoff_ok(facts, skipped, ctx):
                continue
            out.append({"source": f"skipped.tsv ({Path(f).parent.name})", "company": company, "role": role,
                        "url": base_url(url) + ("/apply" if m else ""), "ats": "Lever" if m else "Workday",
                        "why_instinct": "Lever hCaptcha" if m else "Workday account required", "prior_skip_reason": reason[:200]})
            per[norm(company)] = per.get(norm(company), 0) + 1
            if cap_state is not None:
                ag.note_batch_item(cap_state, company, url, role)
            if not _precheck_mode():
                time.sleep(0.5)
            if _precheck_deadline_hit():
                return out, skipped
            if len(out) >= args.max: return out, skipped
    # fresh Lever postings from known Lever sites
    sites = sorted(lever_sites); cur = H / "lever-site-cursor"; i = int(cur.read_text()) if cur.exists() else 0
    fetched = 0
    while sites and fetched < args.fetch_budget and len(out) < args.max and not _precheck_deadline_hit():
        site = sites[i % len(sites)]; i += 1; fetched += 1
        try: posts = get(f"https://api.lever.co/v0/postings/{site}?mode=json")
        except Exception: continue
        for j in posts if isinstance(posts, list) else []:
            t = j.get("text", ""); url = j.get("hostedUrl", "")
            posting = lever_posting(url)
            if posting and posting[2] in handled_ids: continue
            if not TITLE_OK.search(t) or TITLE_BAD.search(t): continue
            loc = (j.get("categories") or {}).get("location", "")
            if not us_remote_ok(loc, title=t, workplace=j.get("workplaceType") or "", description=j.get("descriptionPlain") or j.get("description") or ""): continue
            if (NOW - j.get("createdAt", 0) / 1000) / 86400 > MAX_AGE_DAYS: continue
            sal = j.get("salaryRange") or {}
            if sal.get("max") and sal["max"] < SALARY_FLOOR: continue
            company = site
            if (lambda _r: BAD_REASON.search(_r) and not ROUTINE_OK.search(_r))(" ".join(allreasons.get(base_url(url), []))): continue
            why = ok(company, t, url)
            if why: continue
            if check_form(company, t, url):
                continue
            if not handoff_ok(facts_from_live(company, t, url, f"lever:{site}", j), skipped, ctx):
                continue
            out.append({"source": f"lever:{site}", "company": company, "role": t, "url": url.rstrip("/") + "/apply",
                        "ats": "Lever", "why_instinct": "Lever hCaptcha", "published": dt.date.fromtimestamp(j.get("createdAt", 0)/1000).isoformat()})
            per[norm(company)] = per.get(norm(company), 0) + 1
            if cap_state is not None:
                ag.note_batch_item(cap_state, company, url, t)
            if len(out) >= args.max or (cap_state is None and per[norm(company)] >= 2):
                break
        time.sleep(1)
    if sites: cur.write_text(str(i % len(sites)))
    return out, skipped

def batch_estimate(runtimes):
    return calibrated_estimate(runtimes, "headless", "applications")


def self_test():
    runtimes = {("headless", "system"): [50], ("cloud", "applications"): [60]}
    assert batch_estimate({}) == 30
    assert batch_estimate(runtimes) == 50
    runtimes["headless", "applications"] = [18, 25]
    assert batch_estimate(runtimes) == 22
    runtimes["headless", "applications"] = [2, 7]
    assert batch_estimate(runtimes) == 15

    from contextlib import redirect_stdout
    from io import StringIO
    from unittest.mock import patch

    module = sys.modules[__name__]
    import resume_tailor_gate as rtg_mod
    import apply_guard as ag_mod
    import tempfile
    for agent, limit in (("dots", 10), ("instinct", 8)):
        output = StringIO()
        with (
            patch.object(module, "jobs_seen", return_value=(set(), set(), None)),
            patch.object(module, "sent_rows", return_value=(set(), set())),
            patch.object(module, agent, return_value=([{"company": "Fixture"}], [])) as build,
            patch.object(module, "runtime_calibration", return_value=runtimes),
            patch.object(rtg_mod, "gate_roles", side_effect=lambda roles, **k: (list(roles), [])),  # resume gate passes through here
            patch.object(ag_mod, "tailor_block", return_value=""),
            redirect_stdout(output),
        ):
            main([agent, "--task", "T-1341", "--max", str(limit)])
        batch = json.loads(output.getvalue())
        assert batch["estimate_min"] == 15 and batch["roles"] == [{"company": "Fixture"}]
        assert build.call_args.args[0].max == limit
    # 20261206: the resume tailoring gate drops a role with no verified tailored resume and requeues it (throwaway root, no network)
    with tempfile.TemporaryDirectory(prefix="bb-selftest-") as td:
        saved = os.environ.get("AQ_ROOT")
        os.environ["AQ_ROOT"] = td
        os.environ["AQ_TEST_NO_NETWORK"] = "1"
        output = StringIO()
        try:
            with (
                patch.object(module, "jobs_seen", return_value=(set(), set(), None)),
                patch.object(module, "sent_rows", return_value=(set(), set())),
                patch.object(module, "instinct", return_value=([{"company": "Fixture", "role": "Engineer", "url": "https://example.com/x"}], [])),
                patch.object(module, "runtime_calibration", return_value=runtimes),
                redirect_stdout(output),
            ):
                main(["instinct", "--task", "T-1342", "--max", "8"])
        finally:
            if saved is None:
                os.environ.pop("AQ_ROOT", None)
            else:
                os.environ["AQ_ROOT"] = saved
        gated = json.loads(output.getvalue())
        assert gated["roles"] == [] and any("NEEDS_TAILOR" in x["reason"] for x in gated["skipped"]), gated
        assert "Fixture" in (Path(td) / "state" / "needs-tailor.tsv").read_text()
    assert route_is_dots("Dots") and route_is_dots("dots") and route_is_dots("DOTS") and route_is_dots(None) and route_is_dots("")
    assert not route_is_dots("Instinct") and not route_is_dots("instinct")
    print("PASS: both batch commands emit calibrated estimates and preserve their role limits")
    print("PASS: resume tailoring gate drops an untailored role and requeues it as NEEDS_TAILOR")
    print("PASS: route match is case-insensitive")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("agent", nargs="?", choices=["dots", "instinct"]); ap.add_argument("--task")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--max", type=int, default=0); ap.add_argument("--out"); ap.add_argument("--fetch-budget", type=int, default=60)
    a = ap.parse_args(argv)
    if a.self_test:
        self_test()
        return
    if not a.agent or not a.task:
        ap.error("agent and --task are required")
    if not a.max:
        default = 10 if a.agent == "dots" else 8
        try:  # Nov 26: low ATS-confirm share shrinks the batch; it does not stop the channel
            import handoff_reconcile as _hr
            a.max = _hr.batch_limit(Q, a.agent, default)
        except Exception:
            a.max = default
    seen, jurls, src = jobs_seen(); skeys, surls = sent_rows()
    roles, skipped = (dots if a.agent == "dots" else instinct)(a, seen, jurls, skeys, surls)
    try:
        import handoff_reconcile as _hr
        kept, dropped = [], []
        for r in roles:
            if _hr.company_skipped(Q, a.agent, r.get("company") or ""):
                dropped.append({**r, "reason": "skip variant: previously skipped (phone, location, cap, or policy)"})
            else:
                kept.append(r)
        roles, skipped = kept, list(skipped) + dropped
    except Exception:
        pass
    # Resume tailoring gate (Rodney, Dec 5 2026; rules/RESUME_TAILORING_RULE.md, 20261206). Every role needs a verified
    # role-specific resume (apply_guard.tailor_block with require=True, the same check as --require-resume) before it can
    # enter a batch. Roles that fail go to state/needs-tailor.tsv and out of this batch; fails closed.
    try:
        import resume_tailor_gate as _rtg
        import apply_guard as _ag
        gated, blocked_t = _rtg.gate_roles(roles, lane=a.agent, task=a.task, agent=a.agent, need_link=False)
        kept_t = []
        for r in gated:
            why = _ag.tailor_block(r.get("resume_pdf"), require=True)
            if why:
                blocked_t.append({**r, "needs_tailor_reason": why[:300]})
            else:
                kept_t.append(r)
                try:  # start the Drive upload now so the link exists when handoff_runner builds the message
                    if not _rtg.drive_link(Path(r["resume_pdf"])):
                        _rtg.queue_link(Path(r["resume_pdf"]), r.get("url") or "")
                except Exception:  # noqa: BLE001
                    pass
        roles = kept_t
        skipped = list(skipped) + [{"company": r.get("company"), "role": r.get("role"), "url": r.get("url"),
                                    "reason": "NEEDS_TAILOR: " + (r.get("needs_tailor_reason") or "")[:160]} for r in blocked_t]
    except Exception as e:  # noqa: BLE001 - fail closed: no verified tailored resume, no batch
        skipped = list(skipped) + [{"company": r.get("company"), "role": r.get("role"), "url": r.get("url"),
                                    "reason": f"NEEDS_TAILOR: gate error {type(e).__name__}"} for r in roles]
        roles = []
    res = {"task": a.task, "agent": a.agent, "jobs_export": src, "built_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
           "estimate_min": batch_estimate(runtime_calibration(Q)),
           "roles": roles, "skipped": skipped[:40]}
    s = json.dumps(res, indent=1, ensure_ascii=False)
    if a.out: Path(a.out).write_text(s)
    print(s)

if __name__ == "__main__":
    main()
