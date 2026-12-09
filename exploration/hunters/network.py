"""Public company trigger tracking. No private contact records are accepted or stored."""
from .common import fetch_json
COMPANIES={"GiveCampus","Kapital","Reality Defender","Solid"}
TRIGGERS={"funding","launch","hiring"}

def scan(fetcher, feeds):
    out=[]
    for company,url in feeds.items():
        if company not in COMPANIES: continue
        rows=fetch_json(fetcher,url)
        if isinstance(rows,dict): rows=rows.get("items",[])
        for row in rows:
            trigger=str(row.get("trigger","")).lower()
            if trigger in TRIGGERS and row.get("proof_url") and row.get("public",True):
                out.append({"company":company,"trigger":trigger,"proof_url":row["proof_url"],"asset":"draft working asset","status":"draft"})
    return out
