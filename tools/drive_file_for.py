#!/usr/bin/env python3
"""drive_file_for: where a file belongs in Rodney's Google Drive (Example Business).

Usage:
  drive_file_for.py KIND [--product NAME] [--topic TEXT] [--date YYYY-MM-DD] [--json]
  drive_file_for.py --list
KIND is a file kind or alias from docs/drive_filing_map.json (resume, invoice, interview prep, product spec, newsletter issue ...).
Prints the Drive folder path and id, the required format, the naming pattern, an example name and who can see the file.
Exit 0 on a match, 2 when nothing matches (then use the Needs Review folder and flag it to Rodney).
Canonical rule: rules/DRIVE_FILING_RULE.md. Create the file directly in the folder (create_file with parentId); never create it
in My Drive root and move it later, the Drive connector can only write to files and folders it created.
"""
import argparse, datetime, json, re, sys
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "docs" / "drive_filing_map.json"


def load(path=DATA):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def find(data, query):
    q = norm(query)
    kinds = data["kinds"]
    for k in kinds:
        if norm(k["kind"]) == q:
            return k
    for k in kinds:
        if q in [norm(a) for a in k["aliases"]]:
            return k
    for k in kinds:  # all words of the query appear in the kind or an alias
        words = q.split()
        hay = " ".join([norm(k["kind"])] + [norm(a) for a in k["aliases"]])
        if words and all(w in hay for w in words):
            return k
    for k in kinds:
        if any(norm(a) and norm(a) in q for a in [k["kind"]] + k["aliases"]):
            return k
    return None


def lookup(data, query, product=None, topic=None, date=None):
    k = find(data, query)
    if k is None:
        return None
    k = dict(k)
    if product and k["kind"] in ("product spec", "pitch deck", "launch plan", "report", "task output"):
        key = norm(product).replace(" ", "")
        pk = {norm(n).replace(" ", ""): v for n, v in data["products"].items()}
        if k["kind"] in ("product spec", "pitch deck") and key in pk:
            k["folder_path"] = data["root_name"] + "/" + pk[key][0]
            k["folder_id"] = pk[key][1]
    d = date or datetime.date.today().isoformat()
    ex = k["name_pattern"].replace("{YYYY-MM-DD}", d).replace("{YYYY}", d[:4])
    ex = ex.replace("{Product}", product.title() if product else "{Product}").replace("{Topic}", topic or "{Topic}")
    k["example_name"] = ex
    k["never_shared"] = k["visibility"].lower().startswith("never shared")
    return k


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", nargs="?")
    ap.add_argument("--product")
    ap.add_argument("--topic")
    ap.add_argument("--date")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--map", default=str(DATA))
    a = ap.parse_args(argv)
    data = load(a.map)
    if a.list or not a.kind:
        for k in data["kinds"]:
            print(f"{k['kind']:26} {k['folder_id']}  {k['folder_path'].replace(data['root_name'] + '/', '')}")
        return 0
    r = lookup(data, a.kind, a.product, a.topic, a.date)
    if r is None:
        unk = find(data, "unknown")
        print(f"NO MATCH for '{a.kind}'. Use {unk['folder_path']} ({unk['folder_id']}) and flag it to Rodney.", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        print(f"kind:        {r['kind']}")
        print(f"folder:      {r['folder_path']}")
        print(f"folder_id:   {r['folder_id']}")
        print(f"format:      {r['format']}")
        print(f"name:        {r['name_pattern']}")
        print(f"example:     {r['example_name']}")
        print(f"visibility:  {r['visibility']}")
        if r.get("note"):
            print(f"note:        {r['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
