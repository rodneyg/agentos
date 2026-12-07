"""Stage-time copy gate: drafts without metadata are flagged when staged, not discovered at send time."""
import json, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _env(tmp):
    os.environ["SEND_QUEUE_PATH"] = str(tmp / "send-queue.tsv")
    os.environ["SEND_QUEUE_HOLDS_PATH"] = str(tmp / "send-queue-holds.tsv")
    (tmp / "send-queue.tsv").write_text("send_at_et\ttask\tto\tsubject\tgmail_draft_id\tstatus\n")


BODY = ("Hi Frank,\n\nI'm confirming my interest in the Project Constellation RFP and plan to submit a proposal "
        "by December 11. I build secure password-protected member platform products. I can send a one page "
        "technical approach within 2 days. Is there a budget range for Stage 1 core public website before "
        "the January 15 deadline?\n\nThanks,\nExample Owner Jr.\n")


def test_missing_meta_is_flagged():
    import send_queue
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d); _env(tmp)
        note = send_queue.stage_copy_gate_note("contact-84d21bc5@example.com", "RFP interest - Frank", BODY, "T-TEST")
        assert note.startswith("COPY-GATE-WILL-HOLD"), note


def test_meta_present_passes():
    import send_queue
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d); _env(tmp)
        (tmp / "send-queue-bodies").mkdir()
        url = "https://meridian-site.s3.us-east-2.amazonaws.com/RFP_Digital-Platform_Project-Constellation_Final.pdf"
        meta = {"company": "Meridian International Center", "company_domain": "meridian.org",
                "recipient": {"name": "Person-36", "title": "Vice President", "title_source_url": url},
                "offer": {"summary": "proposal"},
                "facts": [{"text": "secure password-protected member platform", "url": url},
                          {"text": "Stage 1 core public website January 15", "url": url}]}
        (tmp / "send-queue-bodies" / "T-TEST-fjustice_at_meridian.org.meta.json").write_text(json.dumps(meta))
        os.environ["AQ_ROOT"] = str(tmp)
        note = send_queue.stage_copy_gate_note("contact-84d21bc5@example.com", "RFP interest - Frank", BODY, "T-TEST")
        assert note == "", note


def test_reply_skipped():
    import send_queue
    assert send_queue.stage_copy_gate_note("contact-1022b0c3@example.com", "Re: hello - A", "short", "T") == ""


if __name__ == "__main__":
    test_missing_meta_is_flagged(); test_meta_present_passes(); test_reply_skipped(); print("ok")
