"""Verified methodology intake and isolated benchmark diffs."""
from .common import fetch_json

def scan(fetcher, sources, benchmarker):
    out=[]
    for url in sources:
        record=fetch_json(fetcher,url)
        records=record if isinstance(record,list) else record.get("items",[record])
        for item in records:
            if not item.get("verified") or not item.get("reputable") or not item.get("source_url",url): continue
            before,after=benchmarker(item)
            out.append({"method":item,"benchmark":{"before":before,"after":after,"diff":after-before},"status":"isolated"})
    return out
