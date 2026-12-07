#!/usr/bin/env python3
"""Bring a Mac app to the front deterministically before DWYW types into it (t1581u).

Why: on the Mini, DWYW jobs hunted for TextEdit with Spotlight and cmd+n, and never saw a window.
Root cause (Nov 27 2026): TextEdit's windows were parked off-screen (y about -1300, a display that is no
longer attached), so the app was running but nothing was visible. This helper:
  1. open -a <App>, then AppleScript `activate`;
  2. waits until System Events reports <App> as the frontmost process;
  3. optionally makes a new document/window (TextEdit: `make new document`, no keystrokes);
  4. moves any window that is off the main display back onto it (no HID input is generated);
  5. prints FRONTMOST_OK (exit 0) only when <App> is frontmost with a visible front window,
     otherwise FRONTMOST_FAIL with the reason (exit 3).
Round 2 (Nov 27 2026, 11 AM): `make new document` hung 15 s twice (T-...511715), so new windows are
requested with `ignoring application responses` and confirmed by window count, falling back to cmd+n
only while <App> is verified frontmost. Off-screen windows are moved BEFORE the new window so the
cascade lands on-screen. A usable window means: frontmost app, front window on the main display and
at least 200x100. On success the helper writes .focus_expect (app name) in the task folder; the
screen runner then watches the frontmost app every second and freezes agent input if it changes.
Round 3 (11:45 AM): the real cause of both hangs was macOS Automation consent prompts. tccd logged
"Prompting for access to indirect object TextEdit by WatchdogRunner" (10:48:18) and "... Finder by
WatchdogRunner" (11:38:26). Apple events sent straight to TextEdit or Finder wait on a permission dialog.
WatchdogRunner already holds Accessibility and System Events automation, so this helper talks ONLY to
System Events (frontmost, windows, keystrokes) plus open -a, and reads the screen size from AppKit
(JXA NSScreen, no Apple event). It never asks for a new permission.
Usage: dwyw_focus_app.py "<App>" [--new-window] [--dir TASKDIR] [--json]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

MARGIN = 40
PARK = (120, 90)
NEW_DOC = {}  # no scripted new-document Apple events: they trigger Automation prompts (round 3)
FOCUS_EXPECT = ".focus_expect"
MIN_W, MIN_H = 200, 100


def osa(script, timeout=15):
    r = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    return r.stdout.strip()


def sh(args, timeout=20):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout).returncode


def parse_numbers(text):
    return [int(float(x)) for x in re.findall(r"-?\d+(?:\.\d+)?", text or "")]


def offscreen(pos, size, bounds):
    """True when too little of the window is on the main display to see or click its title bar."""
    x, y = pos
    w, h = size
    x1, y1, x2, y2 = bounds
    if y < y1 or y > y2 - MARGIN:
        return True
    return x + w < x1 + MARGIN or x > x2 - MARGIN


class Mac:
    """Real Mac calls. Tests replace this with a fake."""

    def open_app(self, app):
        return sh(["/usr/bin/open", "-a", app]) == 0

    def activate(self, app):
        osa(f'tell application "System Events" to set frontmost of process "{app}" to true', timeout=8)

    def frontmost(self):
        return osa('tell application "System Events" to get name of first process whose frontmost is true')

    def screen_bounds(self):
        r = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e",
                            'ObjC.import("AppKit"); var f = $.NSScreen.mainScreen.frame; '
                            '[f.size.width, f.size.height].join(",")'],
                           capture_output=True, text=True, timeout=8)
        nums = parse_numbers(r.stdout)
        return (0, 0, nums[0], nums[1]) if len(nums) >= 2 else (0, 0, 1920, 1080)

    def windows(self, app):
        out = osa(f'tell application "System Events" to tell process "{app}" to get {{position, size}} of every window')
        nums = parse_numbers(out)
        n = len(nums) // 4
        # AppleScript returns {{pos1, pos2...}, {size1, size2...}} flattened: first 2n are positions.
        pos = [(nums[2 * i], nums[2 * i + 1]) for i in range(n)]
        size = [(nums[2 * n + 2 * i], nums[2 * n + 2 * i + 1]) for i in range(n)]
        return list(zip(pos, size))

    def move_window(self, app, index, x, y):
        osa(f'tell application "System Events" to tell process "{app}" to set position of window {index} to {{{x}, {y}}}')

    def new_window(self, app):
        if app in NEW_DOC:
            osa(NEW_DOC[app], timeout=6)
            return "applescript"
        return ""

    def cmd_n(self, app):
        osa(f'tell application "System Events" to tell process "{app}" to keystroke "n" using command down', timeout=6)
        return "cmd+n"

    def write_expect(self, directory, app):
        if directory:
            d = Path(directory)
            (d / FOCUS_EXPECT).write_text(app + "\n", encoding="utf-8")

    def close_front_unsaved(self, app):
        """cmd+w on the front window, then press the sheet's Delete / Don't Save button. System Events only."""
        osa(f'tell application "System Events" to tell process "{app}" to keystroke "w" using command down', timeout=8)
        time.sleep(0.8)
        # The keep/save sheet on macOS 26 exposes no named buttons to AX; cmd+Delete is its Delete / Don't Save.
        script = (f'tell application "System Events" to tell process "{app}"\n'
                  'if (count of windows) > 0 and (count of sheets of window 1) > 0 then\n'
                  'key code 51 using command down\n'
                  'return "sheet: cmd+delete"\n'
                  'end if\n'
                  'return "no sheet"\nend tell')
        return osa(script, timeout=8)

    def clear_expect(self, directory):
        if directory:
            try:
                (Path(directory) / FOCUS_EXPECT).unlink()
            except OSError:
                pass

    def note_input(self, directory):
        """Stamp .agent_input in-process via desktop_guard.note_agent_input (fast) so the runner never
        reads our synthetic input as Rodney's. Falls back to writing the same file directly."""
        if directory:
            try:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                import desktop_guard  # noqa: E402
                desktop_guard.note_agent_input(directory)
                return
            except Exception:  # noqa: BLE001
                pass
            try:
                path = Path(directory).expanduser().resolve() / ".agent_input"
                tmp = path.with_name(".agent_input.tmp")
                tmp.write_text(f"{time.time()}\n", encoding="utf-8")
                tmp.replace(path)
            except OSError:
                pass


def _stamped(mac, directory, fn, *args):
    """t1581u r6: stamp agent input before and after every synthetic action. T-...512419 yielded twice
    (12:28:34, 12:32:38 ET, hid_idle 0.4 to 0.6 s) on the helper's own cmd+n before dwyw had typed anything."""
    mac.note_input(directory)
    try:
        return fn(*args)
    finally:
        mac.note_input(directory)


def focus(app, new_window=False, directory=None, mac=None, sleep=time.sleep, wait_s=6.0):
    mac = mac or Mac()
    steps = []
    clear = getattr(mac, "clear_expect", None)
    if clear:
        clear(directory)  # the runner's focus watch pauses while we switch apps
    mac.note_input(directory)
    mac.open_app(app)
    steps.append("open -a")
    try:
        _stamped(mac, directory, mac.activate, app)
        steps.append("activate")
    except Exception as e:  # noqa: BLE001
        steps.append(f"activate failed: {e}")
    front = ""
    deadline = time.time() + wait_s
    while True:
        try:
            front = mac.frontmost()
        except Exception:  # noqa: BLE001
            front = ""
        if front == app or time.time() >= deadline:
            break
        try:
            _stamped(mac, directory, mac.activate, app)
        except Exception:  # noqa: BLE001
            pass
        sleep(0.4)
    if front != app:
        return {"ok": False, "reason": f"frontmost is {front or 'unknown'}, not {app}", "steps": steps}
    bounds = mac.screen_bounds()

    def park_offscreen():
        n = 0
        for i, (pos, size) in enumerate(mac.windows(app), start=1):
            if offscreen(pos, size, bounds):
                _stamped(mac, directory, mac.move_window, app, i, PARK[0] + 24 * n, PARK[1] + 24 * n)
                n += 1
        return n

    moved = park_offscreen()
    if new_window:
        before = len(mac.windows(app))
        how = ""
        try:
            how = mac.new_window(app)
        except Exception as e:  # noqa: BLE001
            steps.append(f"scripted new window failed: {str(e)[:80]}")
        got = False
        for _ in range(10):
            sleep(0.4)
            if len(mac.windows(app)) > before:
                got = True
                break
        if not got:
            try:
                if mac.frontmost() == app and hasattr(mac, "cmd_n"):
                    how = _stamped(mac, directory, mac.cmd_n, app)
                    for _ in range(10):
                        sleep(0.4)
                        if len(mac.windows(app)) > before:
                            got = True
                            break
            except Exception as e:  # noqa: BLE001
                steps.append(f"cmd+n failed: {str(e)[:80]}")
        steps.append(("new window via " + how) if got else "no new window appeared")
        if not got:
            return {"ok": False, "reason": "new window did not appear", "steps": steps}
        moved += park_offscreen()
    if moved:
        steps.append(f"moved {moved} off-screen window(s) onto the main display")
    try:
        _stamped(mac, directory, mac.activate, app)
    except Exception:  # noqa: BLE001
        pass
    sleep(0.3)
    wins = mac.windows(app)
    front = mac.frontmost()
    if front != app:
        return {"ok": False, "reason": f"frontmost changed to {front}", "steps": steps}
    if not wins:
        return {"ok": False, "reason": f"{app} is frontmost but has no window", "steps": steps}
    if offscreen(wins[0][0], wins[0][1], bounds):
        return {"ok": False, "reason": "front window is still off-screen", "steps": steps, "window": wins[0]}
    if wins[0][1][0] < MIN_W or wins[0][1][1] < MIN_H:
        return {"ok": False, "reason": f"front window too small to use: {wins[0][1]}", "steps": steps}
    try:
        if hasattr(mac, "write_expect"):
            mac.write_expect(directory, app)
    except OSError:
        pass
    mac.note_input(directory)
    return {"ok": True, "frontmost": front, "window": {"position": wins[0][0], "size": wins[0][1]},
            "screen": bounds, "steps": steps}


def close_unsaved(app, directory=None, mac=None, sleep=time.sleep):
    """Close the front window of <app> without saving and confirm one window fewer."""
    mac = mac or Mac()
    try:
        if mac.frontmost() != app:
            return {"ok": False, "reason": f"{app} is not frontmost; not sending keys"}
        before = len(mac.windows(app))
        mac.note_input(directory)
        how = _stamped(mac, directory, mac.close_front_unsaved, app)
        for _ in range(10):
            sleep(0.4)
            if len(mac.windows(app)) < before:
                if hasattr(mac, "clear_expect"):
                    mac.clear_expect(directory)
                return {"ok": True, "closed": how, "windows_before": before, "windows_after": before - 1}
        return {"ok": False, "reason": f"window count stayed {before} after close ({how})"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": str(e)[:200]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("app")
    ap.add_argument("--new-window", action="store_true")
    ap.add_argument("--close-unsaved", action="store_true", help="close the front window without saving, then exit")
    ap.add_argument("--dir")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.close_unsaved:
        res = close_unsaved(a.app, directory=a.dir)
        print(("CLOSED_OK " if res["ok"] else "CLOSE_FAIL ") + json.dumps(res))
        return 0 if res["ok"] else 3
    res = focus(a.app, new_window=a.new_window, directory=a.dir)
    if a.json:
        print(json.dumps(res))
    print(("FRONTMOST_OK " if res["ok"] else "FRONTMOST_FAIL ") + (json.dumps(res.get("window")) if res["ok"] else res["reason"]))
    return 0 if res["ok"] else 3


if __name__ == "__main__":
    sys.exit(main())
