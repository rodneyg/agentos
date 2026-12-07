#!/usr/bin/env python3
"""Model-free external evidence check for submission-type task outputs.
Usage: verify_external.py <file.tsv> [--expect TEXT ...]
Rows whose status claims an outcome (listed, submitted, pending-review, applied,
sent, merged, posted, live) must have real external evidence:
- github.com/<o>/<r>/pull/<n> with status merged: gh pr view says MERGED
- status listed/live/posted with an http(s) url: url fetches 2xx and, when the
  page is readable, contains one of the expected texts (default: product name
  column or 'Vouch'). A bot wall (403/429/503 challenge) needs a screenshot in
  evidence/ named after the platform.
- status submitted/pending-review/applied/sent: a proof/note/evidence field that
  names an existing file, a Gmail message id, or a URL that fetches 2xx.
- any launch_date/go_live column more than 90 days out is a content error.
Exit 1 with a list of failures. Rodney t813u/t815u, Nov 20 2026.
"""
import csv, sys, os, re, subprocess, datetime, urllib.request, glob

CLAIM = {'listed','submitted','pending-review','applied','sent','merged','posted','live','done','success'}

def fetch(url):
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Macintosh) verify_external'})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read(400000).decode('utf-8', 'ignore')
    except urllib.error.HTTPError as e:
        return e.code, ''
    except Exception as e:
        return 0, str(e)

def parse_date(s):
    s = (s or '').strip()
    for fmt in ('%Y-%m-%d', '%b %d %Y', '%B %d %Y', '%b %d, %Y', '%B %d, %Y'):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None

def main():
    args = sys.argv[1:]
    if not args:
        print('usage: verify_external.py file.tsv [--expect TEXT ...]'); return 2
    path = args[0]
    expect = args[args.index('--expect')+1:] if '--expect' in args else []
    base = os.path.dirname(os.path.abspath(path))
    rows = list(csv.DictReader(open(path, encoding='utf-8-sig'), delimiter='\t'))
    fails, oks = [], 0
    today = datetime.date.today()
    for i, r in enumerate(rows, 2):
        low = {k.lower().strip(): (v or '').strip() for k, v in r.items() if k}
        status = low.get('status', '').lower()
        if status not in CLAIM:
            continue
        name = low.get('platform') or low.get('company') or low.get('task') or f'row{i}'
        url = low.get('url') or low.get('link') or ''
        proof = ' '.join(low.get(k, '') for k in ('proof', 'evidence', 'note', 'receipt'))
        for dk in ('launch_date', 'go_live', 'live_date'):
            d = parse_date(low.get(dk, ''))
            if d and (d - today).days > 90:
                fails.append(f'{name}: {dk} {d} is more than 90 days out (content error)')
        for y in re.findall(r'\b(20[2-9]\d)\b', ' '.join(low.values())):
            if int(y) > today.year + 1:
                fails.append(f'{name}: mentions year {y}, check dates (content error)')
        texts = expect or [t for t in (low.get('product'), 'Vouch') if t]
        m = re.search(r'github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)', url + ' ' + proof)
        if status == 'merged':
            if not m:
                fails.append(f'{name}: merged but no PR url'); continue
            st = subprocess.run(['gh', 'pr', 'view', m[2], '-R', m[1], '--json', 'state', '-q', '.state'],
                                capture_output=True, text=True).stdout.strip()
            if st != 'MERGED':
                fails.append(f'{name}: PR {m[1]}#{m[2]} state {st or "unknown"}, not MERGED'); continue
            oks += 1; continue
        shots = glob.glob(os.path.join(base, 'evidence', '*'))
        def shot_for():
            key = re.sub(r'[^a-z0-9]', '', name.lower())[:8]
            return any(key and key in re.sub(r'[^a-z0-9]', '', os.path.basename(s).lower()) for s in shots)
        if status in ('listed', 'live', 'posted') and url.startswith('http'):
            code, body = fetch(url)
            if 200 <= code < 300:
                if body and not any(t.lower() in body.lower() for t in texts):
                    fails.append(f'{name}: {url} loads but does not mention {texts}')
                else:
                    oks += 1
            elif code in (403, 429, 503) and shot_for():
                oks += 1
            else:
                fails.append(f'{name}: {url} returned {code} and no screenshot')
            continue
        files = [p for p in re.findall(r'[\w./-]+\.(?:png|jpg|jpeg|pdf|html|eml|txt)', proof)
                 if os.path.exists(os.path.join(base, p)) or os.path.exists(p)]
        msgid = re.search(r'\b[0-9a-f]{16}\b', proof)
        if files or msgid or shot_for():
            oks += 1; continue
        if url.startswith('http'):
            code, _ = fetch(url)
            if 200 <= code < 300 or (code in (403, 429, 503) and shot_for()):
                oks += 1; continue
        fails.append(f'{name}: status {status} with no external evidence (file, Gmail id, or live url)')
    for f in fails:
        print('FAIL', f)
    print(f'verify_external: ok={oks} fail={len(fails)}')
    return 1 if fails else 0

if __name__ == '__main__':
    sys.exit(main())
