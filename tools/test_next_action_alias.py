import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import google_outbox as g
assert g.alias_tasks_field("Next action") == "Notes"
hdr = ["ID", "Notes", "Status"]
assert g.header_mismatch_reason({"headers": hdr}, {"field": "Next action", "key_header": "ID"}) == ""
assert g.header_mismatch_reason({"headers": hdr}, {"field": "Bogus", "key_header": "ID"}).startswith("header mismatch")
print("ok")
