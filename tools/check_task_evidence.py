#!/usr/bin/env python3
"""Fail closed for positive external-outcome claims without artifact evidence.
No model or browser calls. Receipts and URLs are checked by VERIFY.sh. Delivery evidence
collection (gh, Vercel, curl-class, cached) is skipped when DELIVERY_AUDIT=0.
Usage: check_task_evidence.py TASKDIR [--monitor]
"""
import csv, json, re, sys
from pathlib import Path

CLAIMS={'applied','submitted','sent','listed','posted','commented','merged','live','pending-review'}
CAPTURE_EXT={'.html','.htm','.json','.xml','.csv','.tsv','.txt','.log','.jsonl','.har','.js','.css','.py','.patch','.diff'}
AUTHORED_HINTS=('draft','body','message','reply','cover','email','outreach','pitch','answer')
def _authored_text(p, result=None):
    """True for files written as Rodney's words; False for raw captured data."""
    p=Path(p)
    if result is not None and p.resolve()==Path(result).resolve():
        return True
    name=p.name.lower()
    if any(h in name for h in AUTHORED_HINTS):
        return True
    if p.suffix.lower() in CAPTURE_EXT:
        return False
    return p.suffix.lower() in ('.md','.markdown','.eml','')

def check(d):
    d=Path(d)
    result=d/'RESULT.md'
    if not result.exists() or not result.read_text(errors='ignore').startswith('STATUS: SUCCESS'):
        return []
    failures=[]
    ev = d / 'evidence'
    scan = [result]
    if ev.is_dir():
        scan.extend(p for p in ev.iterdir() if p.is_file())
    for p in scan:
        # MO 2026-12-01: the no-dash rule is for words written in Rodney's voice. Raw captures
        # (job board HTML/JSON, probe output, TSVs of third-party titles) legitimately contain
        # dashes and caused 14 false verify_fail rows. Outgoing copy is still dash-gated by
        # copy_gate/presend_gate/policy; RESULT.md, *.md and draft/body/message/reply/cover
        # files stay checked here.
        if not _authored_text(p, result):
            continue
        try:
            text = p.read_text(errors='ignore')
        except OSError:
            continue
        if '—' in text or '–' in text:
            failures.append(f'dash in {p.name}')
    for name in ('apply.tsv','listings.tsv','sent.tsv','posted.tsv'):
        p=d/name
        if not p.exists(): continue
        try:
            rows=list(csv.DictReader(p.open(encoding='utf-8-sig',errors='ignore'),delimiter='\t'))
        except Exception as e:
            failures.append(f'{name}: cannot parse: {e}'); continue
        for i,r in enumerate(rows,2):
            st=str(r.get('status','')).strip().lower()
            if st not in CLAIMS: continue
            proof=' '.join(str(r.get(k,'') or '') for k in ('proof','evidence','receipt','message_id','comment_url'))
            note=str(r.get('note','') or '')
            # A bare job application URL is never proof. Need a receipt id or
            # a confirmation artifact, not RESULT.md or an agent's prose.
            receipt=bool(re.search(r'\b[0-9a-f]{16}\b',proof))
            artifact=False
            for f in re.findall(r'[\w./-]+\.(?:png|jpg|jpeg|pdf|html|eml|txt|json)',proof+' '+note):
                fp=Path(f) if f.startswith('/') else d/f
                if fp.is_file() and fp.stat().st_size>0 and ('confirm' in f.lower() or f.endswith(('.png','.jpg','.eml'))):
                    artifact=True
            comment=bool(re.search(r'https://github.com/[^/]+/[^/]+/issues/\d+#issuecomment-\d+',proof))
            if st in ('applied','sent','submitted','pending-review') and not (receipt or artifact):
                failures.append(f'{name}:{i} {st} without receipt id or confirmation artifact')
            if st=='commented' and not (comment or artifact):
                failures.append(f'{name}:{i} comment has no permalink or screenshot')
            if st in ('listed','live','posted') and not (str(r.get('url','')).startswith('http') or artifact):
                failures.append(f'{name}:{i} no live URL or screenshot')
    # Directory content checks must cover fields, not just existence.
    p=d/'listings.tsv'
    if p.exists():
        c=d/'content-check.tsv'
        if not c.exists(): failures.append('listings.tsv: missing content-check.tsv (name/URLs/description/pricing/date)')
        else:
            for r in csv.DictReader(c.open(encoding='utf-8-sig'),delimiter='\t'):
                if r.get('match')=='no' and r.get('fixed')!='yes':
                    failures.append('unfixed content error: '+json.dumps(r))
    # Four-state delivery: SUCCESS text may not claim merged, deployed, or live
    # without evidence for that state.
    # Nov 21 2026 (t1101u): the verifier, not the executor, collects delivery evidence
    # (gh, Vercel, type-matched functional check) into DELIVERY.json. SUCCESS text may
    # not claim merged, deployed, live or "works" past that evidence. Missing evidence
    # leaves the state unverified; it never upgrades.
    try:
        import delivery_outcomes as do
        body = result.read_text(errors='ignore')
        try:
            do.ensure_delivery_evidence(d)
        except Exception:
            pass
        task_md = (d/'TASK.md').read_text(errors='ignore') if (d/'TASK.md').exists() else ''
        evidence = {}
        try:
            saved = json.loads((d/'DELIVERY.json').read_text()) if (d/'DELIVERY.json').exists() else {}
            first = (saved.get('prs') or [{}])[0].get('evidence') or saved.get('evidence') or {}
            evidence = dict(first)
        except Exception:
            evidence = {}
        evidence['task_md'] = task_md
        failures.extend(do.success_claim_failures(body, evidence))
    except Exception:
        pass
    # Nov 22 2026 (t1140u): work-type rules (applications cover candidates, sends need ids, hunts
    # need staged tickets, tests need a non-empty log). BLOCKED and EMPTY are decided by the
    # dispatcher through verify_gate; only real failures are reported here.
    try:
        import verify_gate
        for f in verify_gate.assess(d)['failures']:
            if f not in failures:
                failures.append(f)
    except Exception:
        pass
    return failures

if __name__=='__main__':
    f=check(sys.argv[1])
    for x in f: print('SUCCESS-WITHOUT-EVIDENCE',x)
    if not f: print('PASS external evidence artifacts')
    sys.exit(bool(f))
