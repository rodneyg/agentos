"""RFP named sole contact counts as the decision-maker (MON-1130-TOP10, Nov 25 2026)."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import copy_gate as cg

RFP = "https://www.charlotteworks.com/rfp-navigator.pdf"
BODY = (
    "Hi Kevin,\n\nI read the AI Enabled Workforce and Ecosystem Navigator RFP and I plan "
    "to submit a proposal by January 8. Please register me as a prospective proposer so I get "
    "the Q&A addendum. I'd price a right sized core MVP with transparent pricing, plus modular "
    "pricing options, and I can send a one page architecture sketch within 2 days of the briefing. "
    "Could you send the data schema documentation?\n\nThanks,\nExample Owner Jr.\n"
)
FACT = {"text": "right sized core MVP with transparent pricing, plus modular pricing options", "url": RFP}


def _item(sole=True, title="Procurement Contact"):
    rec = {"name": "Person-35", "title": title, "title_source_url": RFP}
    if sole:
        rec["rfp_sole_contact"] = True
    return {
        "to": "contact-2ae19cef@example.com",
        "subject": "RFP interest - Kevin",
        "body": BODY,
        "mode": "cold",
        "company": "Charlotte Works",
        "company_domain": "charlotteworks.com",
        "recipient": rec,
        "offer": {"summary": "right sized MVP proposal by January 8"},
        "facts": [FACT],
        "when": "2026-11-25T12:00:00-05:00",
    }


def test_sole_contact_is_tier_two():
    res = cg.evaluate(_item(sole=True, title="Procurement Contact"))
    assert res["title_tier"] == 2, res
    assert res["passed"] is True, res
    assert res["components"]["decision_maker"] >= 17, res["components"]
    assert not any("budget owner" in r for r in res["reasons"]), res["reasons"]


def test_without_flag_stays_tier_zero():
    res = cg.evaluate(_item(sole=False, title="Procurement Contact"))
    assert res["title_tier"] == 0, res
    assert any("budget owner" in r for r in res["reasons"]), res["reasons"]


def test_flag_without_source_url_does_not_elevate():
    item = _item(sole=True)
    item["recipient"]["title_source_url"] = ""
    res = cg.evaluate(item)
    assert res["title_tier"] == 0, res


def test_existing_vp_title_stays_tier_two_or_higher():
    res = cg.evaluate(_item(sole=True, title="Vice President, Open Diplomacy Programs"))
    assert res["title_tier"] >= 2, res
    assert res["passed"] is True, res


def test_target_score_honors_flag():
    t = {
        "to": "contact-2ae19cef@example.com",
        "name": "Person-35",
        "title": "Procurement Contact",
        "title_source_url": RFP,
        "rfp_sole_contact": True,
        "offer_value_usd": 5000,
        "fit": 4,
        "buyer_evidence_age_days": 7,
    }
    scored = cg.target_score(t)
    assert scored["components"]["decision_maker"] >= 26, scored


if __name__ == "__main__":
    test_sole_contact_is_tier_two()
    test_without_flag_stays_tier_zero()
    test_flag_without_source_url_does_not_elevate()
    test_existing_vp_title_stays_tier_two_or_higher()
    test_target_score_honors_flag()
    print("ok")
