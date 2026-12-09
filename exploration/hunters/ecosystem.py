"""Collect public repository signals for draft technical contributions."""
from .common import fetch_json

def scan(fetcher, endpoints):
    signals=[]
    for url in endpoints:
        data=fetch_json(fetcher,url)
        rows=data if isinstance(data,list) else data.get("items",[])
        for row in rows:
            if row.get("state","open")!="open": continue
            if not (row.get("proof_url") or row.get("reproducible") or row.get("benchmark")): continue
            signals.append({"source_url":url,"signal":row,"artifact":"draft reproducible fix or benchmark","status":"draft"})
    return signals
