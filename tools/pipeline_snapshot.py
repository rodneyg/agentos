#!/usr/bin/env python3
"""Plain-numbers pipeline snapshot. Stdlib only, read-only except --write-state.

Usage:
  pipeline_snapshot.py             JSON, then one-line summary
  pipeline_snapshot.py --json      JSON only
  pipeline_snapshot.py --summary   one-line summary only
  pipeline_snapshot.py --write-state   also write state/pipeline-snapshot.json and .txt

Deals live in config/pipeline_deals.json (edit there). Stripe cash is read live
from funnels/economic-pathways.json (falls back to the config value).
"""
import json, os, sys, datetime

Q = os.path.expanduser("~/agent-queue")
CFG = os.path.join(Q, "config", "pipeline_deals.json")
ECON = os.path.join(Q, "funnels", "economic-pathways.json")
STATE = os.path.join(Q, "state")

DEFAULT = {
    "as_of": "2026-12-02",
    "short_term": {"per_sale_links": [{"name": "Mac Mini setup link", "per_sale": 149}],
                   "deals": [{"name": "Onuia", "amount": 1500}, {"name": "Person-38", "amount": 300},
                             {"name": "AutoMatch", "amount": 450}, {"name": "3 App Store rescues", "amount": 897},
                             {"name": "4 Upwork jobs", "amount": 3900}]},
    "long_term": {"priced_independent_total": 65547, "priced_independent_includes_short_term": True,
                  "contracts": [{"name": "Company-04 contract", "amount": 130000}]},
    "unpriced": {"active_interviews": 10, "other_named": 15, "filed_applications": 654},
    "stripe_received_fallback": 0,
}


def load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def money(n):
    return "${:,.0f}".format(n)


def build():
    cfg = load_json(CFG)
    source = "config"
    if not isinstance(cfg, dict):
        cfg, source = DEFAULT, "built-in defaults"
    st = cfg.get("short_term", DEFAULT["short_term"])
    lt = cfg.get("long_term", DEFAULT["long_term"])
    up = cfg.get("unpriced", DEFAULT["unpriced"])

    deals = st.get("deals", [])
    short_total = sum(d.get("amount", 0) for d in deals)
    links = st.get("per_sale_links", [])
    priced = lt.get("priced_independent_total", 0)
    contracts = lt.get("contracts", [])
    contracts_total = sum(c.get("amount", 0) for c in contracts)
    long_total = priced + contracts_total

    econ = load_json(ECON)
    stripe_src = "live: funnels/economic-pathways.json"
    try:
        stripe = econ["cash_received"]["amount"]
        stripe_asof = econ["cash_received"].get("as_of")
    except Exception:
        stripe = cfg.get("stripe_received_fallback", 0)
        stripe_src, stripe_asof = "fallback: config", None

    interviews = up.get("active_interviews", 0)
    other = up.get("other_named", 0)
    return {
        "as_of": cfg.get("as_of"),
        "generated": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "deals_source": source,
        "short_term": {
            "per_sale_links": links,
            "deals": deals,
            "deals_total": short_total,
        },
        "long_term": {
            "priced_independent_total": priced,
            "priced_independent_includes_short_term_deals": bool(lt.get("priced_independent_includes_short_term", False)),
            "contracts": contracts,
            "contracts_total": contracts_total,
            "combined_total": long_total,
        },
        "unpriced_opportunities": {
            "total": interviews + other,
            "active_interviews": interviews,
            "other": other,
            "filed_applications": up.get("filed_applications", 0),
        },
        "stripe_received": {"amount": stripe, "as_of": stripe_asof, "source": stripe_src},
    }


def summary(d):
    st, lt, up = d["short_term"], d["long_term"], d["unpriced_opportunities"]
    per = ", ".join("{} per sale".format(money(l["per_sale"])) for l in st["per_sale_links"])
    short = money(st["deals_total"]) + (" + " + per if per else "")
    return ("Pipeline: short-term {} | long-term {} | {} unpriced opportunities "
            "({} active interviews, {} other) | {} applications filed | Stripe received {}"
            .format(short, money(lt["combined_total"]), up["total"], up["active_interviews"],
                    up["other"], up["filed_applications"], money(d["stripe_received"]["amount"])))


def main(argv):
    d = build()
    s = summary(d)
    j = json.dumps(d, indent=2)
    if "--write-state" in argv:
        os.makedirs(STATE, exist_ok=True)
        for name, text in (("pipeline-snapshot.json", j + "\n"), ("pipeline-snapshot.txt", s + "\n")):
            tmp = os.path.join(STATE, name + ".tmp")
            with open(tmp, "w") as f:
                f.write(text)
            os.replace(tmp, os.path.join(STATE, name))
    if "--summary" in argv:
        print(s)
    elif "--json" in argv:
        print(j)
    else:
        print(j)
        print(s)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
