#!/usr/bin/env python3
"""US or English-buyer fit filter for consulting lead discovery (Nov 26 2026 overnight review).

Root cause: lead-discovery rounds drifted onto EU public tenders (TED notices for Swedish, Czech, German and Swiss
public bodies, bids in the local language, public procurement procedures). 473 of the night's 1,265 new entities
were tenders Rodney cannot realistically bid on, and they counted as productive discovery.
Rule: a consulting lead is in fit only when the buyer is in the US or an English-speaking market (US, CA, GB, IE,
AU, NZ) and nothing marks it as a non-English public tender. reject_reason(row) returns "" when the row fits.
Rows with no location signal at all are kept (most US startup leads carry no country column).
"""
from __future__ import annotations

import re

ENGLISH = {"us", "usa", "united states", "united states of america", "u.s.", "u.s.a.", "america",
           "ca", "can", "canada", "gb", "gbr", "uk", "united kingdom", "england", "scotland", "wales",
           "ie", "irl", "ireland", "au", "aus", "australia", "nz", "nzl", "new zealand", "remote", "global",
           "worldwide", ""}
COUNTRY_COLS = ("country", "buyer_country", "country_code", "hq_country")
LOCATION_COLS = ("location", "region", "buyer_location")
NON_EN_PLACE = re.compile(r"\b(germany|deutschland|france|sweden|sverige|czech|czechia|switzerland|austria|spain|italy|"
                          r"netherlands|belgium|denmark|finland|norway|portugal|poland|hungary|romania|slovakia|slovenia|"
                          r"bulgaria|croatia|lithuania|latvia|estonia|greece|luxembourg|brazil|mexico|argentina|japan|"
                          r"china|korea|berlin|munich|paris|madrid|stockholm|prague|vienna|zurich|amsterdam|milan|"
                          r"warsaw|copenhagen|oslo|helsinki|lisbon|brussels)\b", re.I)
LANG_COLS = ("bid_languages", "languages", "language", "bid_language")
TENDER_RX = re.compile(r"publications\.europa\.eu|ted\.europa\.eu|\bted notice|e-?tendering|"
                       r"doffin\.no|tenders\.gov\.(pl|sk)|vergabe|ausschreibung|appalti|licitaci|marchespublics|"
                       r"boamp\.fr|contrataciondelestado|mercell|kommersannons|e-avrop|tendsign", re.I)
NON_EN_TLD = {"se", "cz", "de", "ch", "at", "fr", "es", "it", "nl", "be", "dk", "fi", "no", "pt", "pl", "hu", "ro",
              "sk", "si", "bg", "hr", "lt", "lv", "ee", "gr", "lu", "is", "br", "mx", "ar", "cl", "co", "pe", "jp",
              "cn", "kr", "tw", "ru", "ua", "tr", "il", "sa", "ae", "vn", "th", "id", "my", "ph"}
EMAIL_RX = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def _get(row: dict, cols) -> str:
    for c in cols:
        v = str((row or {}).get(c) or "").strip()
        if v:
            return v
    return ""


def reject_reason(row: dict) -> str:
    row = row or {}
    country = _get(row, COUNTRY_COLS).lower()
    if country:
        first = re.split(r"[,;/|]", country)[0].strip()
        tokens = {first} | set(re.findall(r"[a-z.]+(?: [a-z]+)*", country))
        if first not in ENGLISH and not (tokens & (ENGLISH - {""})):
            return f"non-US non-English buyer country {first[:30]}"
    loc = _get(row, LOCATION_COLS)
    if not country and loc and NON_EN_PLACE.search(loc) and not re.search(r"\b(us|usa|united states|remote us)\b", loc, re.I):
        return f"buyer location outside US/English markets ({loc[:30]})"
    langs = _get(row, LANG_COLS).lower()
    if langs and not re.search(r"\b(en|eng|english)\b", langs):
        return f"bid language not English ({langs[:30]})"
    blob = " ".join(str(v) for v in row.values() if v)
    if TENDER_RX.search(blob) and not (country and country.split(",")[0].strip() in ENGLISH - {""}):
        return "non-English public tender (TED or national procurement portal)"
    m = EMAIL_RX.search(_get(row, ("public_email", "email", "business_email", "public_business_email", "contact")))
    if m and not country:
        tld = m.group(0).rsplit(".", 1)[-1].lower()
        if tld in NON_EN_TLD:
            return f"buyer email domain .{tld} outside US/English markets"
    return ""


def fits(row: dict) -> bool:
    return reject_reason(row) == ""


PROMPT_RULE = ("Fit filter (Nov 26 2026): US or English-speaking buyers only (US, Canada, UK, Ireland, Australia, "
               "New Zealand). Do not collect EU or other public tenders (TED, national procurement portals), "
               "non-English bids, or buyers whose only contact is a non-English-market domain. Put a country "
               "column in qualified.tsv.")
