#!/usr/bin/env python3
"""build_batch must treat route=dots the same as Dots (Honeydew was skipped)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_batch as bb  # noqa: E402


def test_route_is_dots_case_insensitive():
    assert bb.route_is_dots("Dots")
    assert bb.route_is_dots("dots")
    assert bb.route_is_dots("DOTS")
    assert bb.route_is_dots(" Dots ")
    assert bb.route_is_dots(None)  # default route is Dots
    assert bb.route_is_dots("")
    assert not bb.route_is_dots("Instinct")
    assert not bb.route_is_dots("instinct")
    assert not bb.route_is_dots("Claude")


if __name__ == "__main__":
    test_route_is_dots_case_insensitive()
    print("PASS 1 test")
