"""RFP screening and proposal/demo-spec drafts. This module never submits bids."""
from datetime import datetime, timezone
from .common import fetch_json

ALLOWED_TERMS=("ai engineering","ai agent","typescript","next.js","react native","python")
REJECT_TERMS=("wordpress-only","wordpress only","wordpress rebuild","prior wordpress portfolio","subcontractors prohibited","no subcontractors","subcontracting is not allowed","must not subcontract")
PORTALS=("SAM.gov","Austin","Farmington Hills","Michigan","Texas")

def eligible(rfp, *, now=None):
    now=now or datetime.now(timezone.utc)
    status=str(rfp.get("status","open")).lower()
    if status not in {"open","active","published"}: return False,"closed or inactive"
    try: posted=datetime.fromisoformat(str(rfp["posted_at"]).replace("Z","+00:00"))
    except Exception: return False,"missing or unreadable posted date"
    if posted.tzinfo is None: posted=posted.replace(tzinfo=timezone.utc)
    if (now-posted).days < 0: return False,"posted date is in the future"
    if (now-posted).days>14: return False,"posted more than 14 days ago"
    text=" ".join(str(rfp.get(k,"")) for k in ("title","description","requirements","location","submission_requirements")).lower()
    if any(x in text for x in REJECT_TERMS): return False,"rejected WordPress or subcontractor requirement"
    if rfp.get("municipal") and (rfp.get("requires_sam_uei") or rfp.get("notarized_within_48h")):
        return False,"municipal UEI or 48-hour notarization requirement"
    if not any(term in text for term in ALLOWED_TERMS): return False,"outside solo remote engineering scope"
    if rfp.get("remote") is False: return False,"not remote"
    return True,"eligible"

def scan(fetcher, feeds, *, now=None):
    drafts=[]
    for source,url in feeds.items():
        if source not in PORTALS: continue
        records=fetch_json(fetcher,url)
        if isinstance(records,dict): records=records.get("items",[])
        for rfp in records:
            ok,reason=eligible(rfp,now=now)
            if ok:
                drafts.append({"source":source,"rfp":rfp,"decision":reason,
                    "demo_spec":{"goal":"working proof for the buyer's scoped need","deliverables":["small runnable demo","verification notes"],"status":"draft"},"proposal_outline":{"scope":str(rfp.get("title","")),"approach":"build and verify a small working demo","terms":"draft for review only"},"status":"draft"})
    return drafts
