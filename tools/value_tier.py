"""Value tier for queued tasks (Rodney operating charter, Nov 20 2026 1:09 PM ET).

A = live interest: recruiter, investor or buyer replies, interview pipeline,
    inbound opportunity sweeps.
B = conversion: job applications to vetted roles, products with traffic or a
    launch date (SafeDose, Vouch, TempleToss Dec 8 PH, ScreenHawk), payments,
    approved outreach to Rodney's existing network (alumni).
C = discovery and sourcing (default).
D = internal maintenance (tests-only, audits, cleanup, logs, PR body fixes).

A one-line VALUE file in the task folder (A, B, C or D) overrides the guess.
Used only as a sort key: higher tiers start first when slots are scarce.
Never raises caps, never starts or skips a job. Errors fall back to C.

rank() (t1102u, Nov 21 2026): tier rank plus tools/outcome_engine.sort_adjust(), learned from
dispatch/attempts.tsv and measured outcomes. Inside a tier, families with higher expected value
per minute go first; families in stop/diminishing state drop one tier; a ticket that matches an
active blocker loop goes last (+5) but still runs when nothing else is ready. tier() is unchanged.
Set VALUE_TIER_NO_EV=1 to use the plain tier rank.
"""
from pathlib import Path
import os
import re

RANK = {"A": 0, "B": 1, "C": 2, "D": 3}
_A = re.compile(r"recruiter|investor|interview|repl(y|ies)|inbound|opportunity-sweep|"
                r"buyer|lead-reply|follow-?up|thank-?you|warm-intro|referral")
_D = re.compile(r"(^|-)tests?(-|$)|audit|cleanup|lint|pr-bodies|dedupe|backfill|reconcile|"
                r"jsdoc|docs-report|disk|(^|-)logs?-|refactor|deployment-audit|merge-plan")
_B = re.compile(r"apply|application|safedose|vouch|templetoss|temple-toss|screenhawk|"
                r"jobs-daily|launch|ph-|product-?hunt|stripe|checkout|pricing|signup|landing|demo|alumni")


# t1166u (Nov 23 2026): economic work (applications, outreach, replies to existing conversations, opportunity
# qualification) must outrank maintenance. overnight_topup._spec defaulted every generated spec to VALUE=B, so
# 'topup-...-tests' maintenance ran as tier B and 42 of 103 Codex launches today went to B-tier tickets, most
# of them maintenance. Maintenance names now stay D whatever a VALUE file says (a VALUE file may still lower a
# tier, or lift a non-maintenance ticket), and economic names sort ahead of product work inside a tier.
_ECON = re.compile(r"apply|application|outreach|repl(y|ies)|recruiter|investor|interview|inbound|buyer|lead|"
                   r"qualif|proposal|follow-?up|referral|warm-intro|opportunit|consult|partnership|sponsor|"
                   r"invoice|payment|checkout|handoff-(instinct|dots)|opp-|roles|jobs-src|job-sourc|discover-roles")
_NOT_ECON = re.compile(r"(^|-)prs?-|pr-refresh|follow-?on|signed-in-channels|changelog|docs-drift|perf-sweep")
_B_ECON = re.compile(r"outreach|qualif|proposal|consult|partnership|sponsor|leads?-")


def _name(entry) -> str:
    # COS 2026-11-23 22:05 ET: "topup-" names the source (overnight top-up), not the kind of work. It used to
    # force tier D and strip the economic flag, so the $5K+ contract-lead scout, consulting recipients and
    # role sweeps sat behind the Codex budget. Classify on the rest of the name; tests stay D.
    name = re.sub(r"^(t-\d+[a-z]?|os-\d+-\d+)-", "", Path(entry).name.lower())
    return re.sub(r"^topup-", "", name)


def name_tier(entry) -> str:
    name = _name(entry)
    if _A.search(name):
        return "A"
    if _D.search(name):
        return "D"
    if _B.search(name) or _B_ECON.search(name):
        return "B"
    return "C"


def is_economic(entry) -> bool:
    try:
        name = _name(entry)
        return bool(_ECON.search(name)) and not _D.search(name) and not _NOT_ECON.search(name)
    except Exception:
        return False


def tier(entry) -> str:
    try:
        entry = Path(entry)
        guess = name_tier(entry)
        override = entry / "VALUE"
        if override.is_file():
            first = override.read_text(errors="ignore").strip()[:1].upper()
            if first in RANK:
                if guess == "D" and RANK[first] < RANK["D"] and not is_economic(entry):
                    return "D"  # maintenance is never promoted by a generated VALUE file
                return first
        return guess
    except Exception:
        pass
    return "C"


def base_rank(entry) -> int:
    return RANK.get(tier(entry), 2)


# t1725u: a CONSTRAINT file (nonempty) ranks above plain VALUE A so dispatch
# prefers work that removes a binding constraint. Lower is sooner.
CONSTRAINT_RANK = -1.0


def has_constraint_tag(entry) -> bool:
    try:
        path = Path(entry) / "CONSTRAINT"
        return path.is_file() and bool(path.read_text(errors="ignore").strip())
    except OSError:
        return False


# t2360u (Rodney Dec 5 2026): 95 PRs merged and nothing released. Tickets that cut or submit a Safe 6.0, Vouch or
# SafeDose release (store submission, TestFlight, Chrome Web Store, build number, release readiness) sort ahead of
# everything. PR merge/fix churn tickets (the family at 11 to 31 percent pass) sort behind normal work.
_RELEASE = re.compile(r"((^|-)(safe|safedose|safe-dose|vouch)(-|\d)[\w-]*(release|asc|testflight|cws|submit|submission|store|build-?\d+|ship|launch-live|crash))|"
                      r"((^|-)(release-readiness|asc-submit|cws-submit|cws-dashboard|testflight)(-|$))|safe-?6")
_PR_CHURN = re.compile(r"(^|-)(fix-pr-|github-pr-[\w]+-\d+-merge|[\w]+-pr\d+-fix)")


def is_release(entry) -> bool:
    try:
        return bool(_RELEASE.search(_name(entry)))
    except Exception:
        return False


def is_pr_churn(entry) -> bool:
    try:
        return bool(_PR_CHURN.search(_name(entry)))
    except Exception:
        return False


def rank(entry):
    if is_release(entry) and not _D.search(_name(entry)):
        return CONSTRAINT_RANK - 1.0  # t2360u: release tickets first
    if is_pr_churn(entry):
        return base_rank(entry) + 2.0  # t2360u: PR merge/fix churn last
    if has_constraint_tag(entry):
        base = CONSTRAINT_RANK - (0.5 if is_economic(entry) else 0.0)
    else:
        base = base_rank(entry) - (0.5 if is_economic(entry) else 0.0)
    if os.environ.get("VALUE_TIER_NO_EV"):
        return base
    try:
        import outcome_engine
        return base + float(outcome_engine.sort_adjust(entry))
    except Exception:
        return base


if __name__ == "__main__":
    import sys
    for arg in sys.argv[1:]:
        print(tier(arg), round(float(rank(arg)), 3), Path(arg).name)


# MO-16 (Nov 28 2026): generators wrote VALUE only when a spec set one, so stage_lint dropped most generated
# tickets ("VALUE invalid or missing"). Every generator now calls ensure_value_file(). Mapping: A = priority or
# Rodney-asked, B = normal, C = low, D = nice-to-have. Without a hint the name tier is used (C default).
_PRIORITY_WORDS = {"A": ("a", "priority", "urgent", "rodney", "rodney-asked", "p0", "p1", "high"),
                   "B": ("b", "normal", "medium", "p2"),
                   "C": ("c", "low", "p3"),
                   "D": ("d", "nice", "nice-to-have", "maintenance", "p4")}


def _from_hint(hint):
    text = str(hint or "").strip().lower()
    if not text:
        return ""
    for letter, words in _PRIORITY_WORDS.items():
        if text in words:
            return letter
    return ""


def declared_value(entry=None, spec=None) -> str:
    """Return A-D for a ticket. Order: spec value, spec priority, an existing VALUE file, a PRIORITY file, name tier."""
    spec = spec or {}
    for key in ("value", "priority"):
        got = _from_hint(spec.get(key))
        if got:
            return got
    if spec.get("rodney_asked"):
        return "A"
    if entry is not None:
        entry = Path(entry)
        for fname in ("VALUE", "PRIORITY"):
            f = entry / fname
            try:
                if f.is_file():
                    got = _from_hint(f.read_text(errors="ignore").strip().splitlines()[0] if f.read_text(errors="ignore").strip() else "")
                    if got:
                        return got
            except (OSError, IndexError):
                pass
        try:
            return name_tier(entry)
        except Exception:
            return "C"
    slug = str(spec.get("slug") or spec.get("title") or "")
    try:
        return name_tier(Path(slug)) if slug else "C"
    except Exception:
        return "C"


def ensure_value_file(entry, spec=None) -> str:
    """Write a valid one-letter VALUE file if missing or invalid. Never overwrites a valid VALUE. Returns the letter."""
    entry = Path(entry)
    f = entry / "VALUE"
    try:
        if f.is_file():
            cur = f.read_text(errors="ignore").strip()[:1].upper()
            if cur in RANK:
                return cur
    except OSError:
        pass
    letter = declared_value(entry, spec)
    if letter not in RANK:
        letter = "C"
    f.write_text(letter + "\n")
    return letter
