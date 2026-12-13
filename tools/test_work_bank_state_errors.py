#!/usr/bin/env python3
"""Regression test for malformed work bank state handling."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import work_bank as wb


def test_missing_state_still_uses_initial_defaults():
    q = Path(tempfile.mkdtemp())
    assert wb.load_state(q) == {"used_min": {}, "last": {}, "overnight_day": ""}


def test_invalid_json_is_not_silently_reset():
    q = Path(tempfile.mkdtemp())
    state_path = q / wb.STATE_REL
    state_path.parent.mkdir(parents=True)
    state_path.write_text('{"used_min": {broken')

    try:
        wb.load_state(q)
    except RuntimeError as error:
        assert str(state_path) in str(error)
        assert isinstance(error.__cause__, __import__("json").JSONDecodeError)
    else:
        raise AssertionError("invalid state was silently replaced with empty budget state")


def test_non_object_json_is_rejected():
    q = Path(tempfile.mkdtemp())
    state_path = q / wb.STATE_REL
    state_path.parent.mkdir(parents=True)
    state_path.write_text("[]")

    try:
        wb.load_state(q)
    except RuntimeError as error:
        assert "expected an object" in str(error)
    else:
        raise AssertionError("non-object state was accepted")


def test_missing_source_is_not_silently_treated_as_empty():
    q = Path(tempfile.mkdtemp())
    source_path = q / wb.BANK_REL

    try:
        wb.items(q)
    except RuntimeError as error:
        assert str(source_path) in str(error)
        assert isinstance(error.__cause__, FileNotFoundError)
    else:
        raise AssertionError("missing work bank source was silently treated as empty")


def test_unreadable_source_is_not_silently_treated_as_empty():
    q = Path(tempfile.mkdtemp())
    source_path = q / wb.BANK_REL
    source_path.parent.mkdir(parents=True)
    source_path.write_text("key\tkind\n")
    original_open = Path.open

    def deny_source(self, *args, **kwargs):
        if self == source_path:
            raise PermissionError("permission denied")
        return original_open(self, *args, **kwargs)

    Path.open = deny_source
    try:
        try:
            wb.items(q)
        except RuntimeError as error:
            assert str(source_path) in str(error)
            assert isinstance(error.__cause__, PermissionError)
        else:
            raise AssertionError("unreadable work bank source was silently treated as empty")
    finally:
        Path.open = original_open


def test_csv_parse_error_includes_source_path_and_cause():
    q = Path(tempfile.mkdtemp())
    source_path = q / wb.BANK_REL
    source_path.parent.mkdir(parents=True)
    source_path.write_text("key\tdescription\nexample\t" + ("x" * 150_000) + "\n")

    try:
        wb.items(q)
    except RuntimeError as error:
        assert str(source_path) in str(error)
        assert isinstance(error.__cause__, __import__("csv").Error)
    else:
        raise AssertionError("CSV parse failure escaped without work bank source context")


def test_missing_attempt_history_is_valid_for_a_fresh_queue():
    q = Path(tempfile.mkdtemp())
    assert wb._attempts_by_key(q) == {}
    assert wb._attempt_lines(q / "dispatch" / "attempts.tsv", 4000) == []


def test_unreadable_attempt_history_is_not_silently_ignored():
    q = Path(tempfile.mkdtemp())
    attempts_path = q / "dispatch" / "attempts.tsv"
    bank_path = q / wb.BANK_REL
    bank_path.parent.mkdir(parents=True)
    bank_path.write_text("key\tlane\testimate_min\nexample\theadless\t40\n")
    original_read_text = Path.read_text

    def deny_attempts(self, *args, **kwargs):
        if self == attempts_path:
            raise PermissionError("permission denied")
        return original_read_text(self, *args, **kwargs)

    Path.read_text = deny_attempts
    try:
        for read in (lambda: wb._attempts_by_key(q), lambda: wb.settled_refund(q, "2026-12-07", "headless")):
            try:
                read()
            except RuntimeError as error:
                assert str(attempts_path) in str(error)
                assert isinstance(error.__cause__, PermissionError)
            else:
                raise AssertionError("unreadable attempt history was silently treated as empty")
    finally:
        Path.read_text = original_read_text


if __name__ == "__main__":
    test_missing_state_still_uses_initial_defaults()
    test_invalid_json_is_not_silently_reset()
    test_non_object_json_is_rejected()
    test_missing_source_is_not_silently_treated_as_empty()
    test_unreadable_source_is_not_silently_treated_as_empty()
    test_csv_parse_error_includes_source_path_and_cause()
    test_missing_attempt_history_is_valid_for_a_fresh_queue()
    test_unreadable_attempt_history_is_not_silently_ignored()
    print("PASS")
