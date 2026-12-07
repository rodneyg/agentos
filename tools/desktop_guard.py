#!/usr/bin/env python3
"""Shared desktop non-interference guard.

Rodney (Nov 21 2026, t1107u): the interactive desktop belongs to him.
Autonomous agents must not steal focus, switch apps or desktops, move the
mouse, type into his active apps, change his clipboard, or open, close, or
alter tabs in his personal Chrome.

Every GUI-requiring job (screen.sh, personal-Chrome AppleScript, peekaboo,
cliclick, pbcopy, Muse, Messages restarts, Dots real-browser handoffs) must
call this guard first. If the user is active or the screen is locked, queue
the job. Do not start it.

Headless work is out of scope: APIs, HTTP, chrome-headless-shell throwaway
profiles (tools/bp_browser.mjs), and the signed-in agent-parallel Chrome for
Testing profile (CDP, background tabs only) may run while he is at the Mac.

CLI:
  desktop_guard.py check [--idle-sec N] [--json]
      exit 0  idle long enough for GUI work
      exit 3  user is active or screen locked: queue the job
      exit 2  usage error
  desktop_guard.py snapshot [--json]
      read-only evidence: frontmost app, focused window, mouse, clipboard
      hash, personal Chrome window count. Never writes the clipboard or
      sends AppleScript to Google Chrome (that can steal focus).
  desktop_guard.py lint [--root DIR]
      fail if a new executable has unguarded osascript/cliclick/pbcopy/
      activate/open -a (no -g) calls.
  desktop_guard.py note-input --dir DIR
      stamp that the screen job just generated input (grace period).
  desktop_guard.py critical-enter --dir DIR [--reason apply-submit]
      hold mid-job yield (duplicate check through the submit click).
  desktop_guard.py critical-leave --dir DIR
      release that hold. If a submit is in flight, leave after it finishes.
  desktop_guard.py yield-decide --dir DIR [--json]
      one mid-job poll: no, yield, or defer_critical.

Environment:
  DESKTOP_GUARD_FORCE=active|idle|locked   tests and one-off overrides
  DESKTOP_GUARD_IDLE_SEC                   default 120
  DESKTOP_GUARD_PROBES=/path/to.json       injected probe values for tests
  DESKTOP_YIELD_FORCE=yield|no             mid-job yield test override
  AQ_TEST_NO_IMSG=1                        regression sandbox: treat as idle
                                           unless FORCE is set; mid-job yield
                                           stays off unless YIELD_FORCE or
                                           PROBES are set
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_IDLE_SEC = 120
EXIT_IDLE = 0
EXIT_QUEUE = 3
EXIT_USAGE = 2

# Files that mention a GUI primitive but do not drive the desktop, or that
# are already covered by a documented exception. New unguarded callers must
# either call this module or be added here with a reason.
ALLOWLIST = {
    "tools/disk_guard.py": "macOS notification banner only; no focus, mouse, clipboard, or Chrome",
    "tools/click.swift": "legacy click binary used only inside an already idle-gated screen job",
    "tools/raise_alert.py": "comment only; production uses a mock or --no-imsg and never calls osascript itself",
    "tools/headless_guard.py": "mentions osascript only to say tests must never call it",
    "tools/grok_budget.py": "prompt text tells a future screen job how to paste; that job still goes through screen.sh",
    "tools/onboarding_sync.py": "mentions open -a Claude only in generated setup guidance; execution is a screen-lane ticket",
    "tools/send_text.py": "Messages UI action is required for iMessage and is only reached through the Mini's authorized text workflow",
}


def queue_path(arg=None) -> Path:
    raw = arg or os.environ.get("AGENT_QUEUE") or str(Path.home() / "agent-queue")
    return Path(raw).expanduser().resolve()


# t1596u (Nov 27 2026): a task Rodney submits from the Do What You Want app is his consent to take the
# screen, so it waits only a short grace with no keyboard/mouse input instead of the 2-minute idle gate.
# Mid-run yield on real user input (poll_yield) and the FocusGuard freeze are unchanged.
DWYW_APP_GRACE_SEC = 8


def threshold_for(directory=None):
    """Idle threshold for one ticket folder: the short DWYW-app grace when it has DWYW_UI, else None (default)."""
    if not directory:
        return None
    try:
        if (Path(directory) / "DWYW_UI").is_file():
            raw = os.environ.get("DESKTOP_GUARD_DWYW_GRACE_SEC")
            try:
                return max(0, int(raw)) if raw else DWYW_APP_GRACE_SEC
            except ValueError:
                return DWYW_APP_GRACE_SEC
    except OSError:
        return None
    return None


def idle_threshold(override=None) -> int:
    if override is not None:
        return int(override)
    raw = os.environ.get("DESKTOP_GUARD_IDLE_SEC")
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return DEFAULT_IDLE_SEC


def _force_mode() -> str:
    return (os.environ.get("DESKTOP_GUARD_FORCE") or "").strip().lower()


def _injected_probes() -> dict:
    path = os.environ.get("DESKTOP_GUARD_PROBES")
    if not path:
        return {}
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def hid_idle_seconds(ioreg_text=None) -> float | None:
    """HID idle time in seconds, from ioreg HIDIdleTime (nanoseconds)."""
    if ioreg_text is None:
        inj = _injected_probes()
        if "hid_idle_seconds" in inj:
            try:
                return float(inj["hid_idle_seconds"])
            except (TypeError, ValueError):
                return None
        try:
            proc = subprocess.run(
                ["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "4"],
                capture_output=True, text=True, timeout=5,
            )
            ioreg_text = proc.stdout or ""
        except (OSError, subprocess.TimeoutExpired):
            return None
    match = re.search(r'"?HIDIdleTime"?\s*=\s*(\d+)', ioreg_text)
    if not match:
        return None
    try:
        return int(match.group(1)) / 1_000_000_000.0
    except ValueError:
        return None


def screen_locked(flag=None) -> bool | None:
    if flag is not None:
        return bool(flag)
    inj = _injected_probes()
    if "locked" in inj:
        return bool(inj["locked"])
    try:
        from Quartz import CGSessionCopyCurrentDictionary
        session = CGSessionCopyCurrentDictionary() or {}
        return bool(session.get("CGSSessionScreenIsLocked"))
    except Exception:
        pass
    # Read-only Swift probe. Does not activate anything.
    script = (
        "import CoreGraphics\n"
        "guard let s = CGSessionCopyCurrentDictionary() as? [String: Any] else { print(\"unknown\"); exit(0) }\n"
        "print((s[\"CGSSessionScreenIsLocked\"] as? Bool) == true ? \"yes\" : \"no\")\n"
    )
    try:
        proc = subprocess.run(
            ["/usr/bin/swift", "-"],
            input=script, capture_output=True, text=True, timeout=8,
        )
        out = (proc.stdout or "").strip()
        if out == "yes":
            return True
        if out == "no":
            return False
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


_SWIFT_SNAPSHOT = r"""
import AppKit
import CoreGraphics
let app = NSWorkspace.shared.frontmostApplication
print("frontmost=\(app?.localizedName ?? "")")
print("bundle=\(app?.bundleIdentifier ?? "")")
if let ev = CGEvent(source: nil) {
  let p = ev.location
  print("mouse=\(p.x),\(p.y)")
}
if let session = CGSessionCopyCurrentDictionary() as? [String: Any] {
  let locked = (session["CGSSessionScreenIsLocked"] as? Bool) == true
  print("locked=\(locked ? "yes" : "no")")
}
guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
  print("chrome_windows=0")
  print("focused=")
  exit(0)
}
var chrome = 0
var focused = ""
for win in info {
  let owner = (win[kCGWindowOwnerName as String] as? String) ?? ""
  let layer = (win[kCGWindowLayer as String] as? Int) ?? 0
  let name = (win[kCGWindowName as String] as? String) ?? ""
  let bounds = (win[kCGWindowBounds as String] as? [String: Any]) ?? [:]
  let w = (bounds["Width"] as? NSNumber)?.doubleValue ?? 0
  let h = (bounds["Height"] as? NSNumber)?.doubleValue ?? 0
  if layer == 0 && w > 0 && h > 0 && focused.isEmpty {
    focused = "\(owner): \(name)"
  }
  if owner == "Google Chrome" && layer == 0 && w > 0 && h > 0 {
    chrome += 1
  }
}
print("focused=\(focused)")
print("chrome_windows=\(chrome)")
"""


def _swift_snapshot() -> dict:
    """One read-only Swift probe for frontmost, mouse, lock, and Chrome windows."""
    try:
        proc = subprocess.run(
            ["/usr/bin/swift", "-"],
            input=_SWIFT_SNAPSHOT, capture_output=True, text=True, timeout=12,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode != 0:
        return {}
    out = {}
    for line in (proc.stdout or "").splitlines():
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        out[key] = val
    result = {}
    if out.get("frontmost") is not None:
        result["frontmost"] = {"name": out.get("frontmost") or "", "bundle": out.get("bundle") or ""}
    if out.get("mouse"):
        try:
            x, y = out["mouse"].split(",", 1)
            result["mouse"] = {"x": float(x), "y": float(y)}
        except ValueError:
            pass
    if "focused" in out:
        result["focused_window"] = out.get("focused") or ""
    if "chrome_windows" in out:
        try:
            result["chrome_windows"] = int(out["chrome_windows"])
        except ValueError:
            pass
    if out.get("locked") in ("yes", "no"):
        result["locked"] = out["locked"] == "yes"
    return result


def frontmost_app() -> dict:
    inj = _injected_probes()
    if "frontmost" in inj:
        data = inj["frontmost"]
        if isinstance(data, dict):
            return {"name": data.get("name") or "", "bundle": data.get("bundle") or ""}
        return {"name": str(data), "bundle": ""}
    try:
        from AppKit import NSWorkspace
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return {
            "name": str(app.localizedName() or "") if app else "",
            "bundle": str(app.bundleIdentifier() or "") if app else "",
        }
    except Exception:
        pass
    script = (
        "import AppKit\n"
        "let app = NSWorkspace.shared.frontmostApplication\n"
        "print(\"\\(app?.localizedName ?? \"\")\\t\\(app?.bundleIdentifier ?? \"\")\")\n"
    )
    try:
        proc = subprocess.run(
            ["/usr/bin/swift", "-"],
            input=script, capture_output=True, text=True, timeout=8,
        )
        line = (proc.stdout or "").strip().split("\t", 1)
        return {"name": line[0] if line else "", "bundle": line[1] if len(line) > 1 else ""}
    except (OSError, subprocess.TimeoutExpired):
        return {"name": "", "bundle": ""}


def focused_window_title() -> str:
    inj = _injected_probes()
    if "focused_window" in inj:
        return str(inj["focused_window"] or "")
    try:
        from Quartz import (
            CGWindowListCopyWindowInfo,
            kCGWindowListOptionOnScreenOnly,
            kCGWindowListExcludeDesktopElements,
            kCGNullWindowID,
        )
        windows = CGWindowListCopyWindowInfo(
            kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
            kCGNullWindowID,
        ) or []
        for win in windows:
            layer = int(win.get("kCGWindowLayer") or 0)
            name = str(win.get("kCGWindowName") or "")
            owner = str(win.get("kCGWindowOwnerName") or "")
            bounds = win.get("kCGWindowBounds") or {}
            w = float(bounds.get("Width") or 0)
            h = float(bounds.get("Height") or 0)
            if layer == 0 and w > 0 and h > 0:
                return f"{owner}: {name}".strip()
    except Exception:
        pass
    return ""


def mouse_position() -> dict:
    inj = _injected_probes()
    if "mouse" in inj:
        data = inj["mouse"] or {}
        return {"x": data.get("x"), "y": data.get("y")}
    try:
        from Quartz import CGEventCreate, CGEventGetLocation
        event = CGEventCreate(None)
        point = CGEventGetLocation(event)
        return {"x": float(point.x), "y": float(point.y)}
    except Exception:
        pass
    return {"x": None, "y": None}


def clipboard_hash() -> str:
    """SHA256 of the current clipboard text. Read only; never writes."""
    inj = _injected_probes()
    if "clipboard_hash" in inj:
        return str(inj["clipboard_hash"] or "")
    try:
        proc = subprocess.run(
            ["/usr/bin/pbpaste"],
            capture_output=True, timeout=5,
        )
        data = proc.stdout or b""
    except (OSError, subprocess.TimeoutExpired):
        data = b""
    return hashlib.sha256(data).hexdigest()


def personal_chrome_windows() -> int | None:
    """On-screen Google Chrome.app window count via CGWindowList. No AppleScript."""
    inj = _injected_probes()
    if "chrome_windows" in inj:
        try:
            return int(inj["chrome_windows"])
        except (TypeError, ValueError):
            return None
    try:
        from Quartz import (
            CGWindowListCopyWindowInfo,
            kCGWindowListOptionOnScreenOnly,
            kCGWindowListExcludeDesktopElements,
            kCGNullWindowID,
        )
        windows = CGWindowListCopyWindowInfo(
            kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
            kCGNullWindowID,
        ) or []
        count = 0
        for win in windows:
            owner = str(win.get("kCGWindowOwnerName") or "")
            layer = int(win.get("kCGWindowLayer") or 0)
            bounds = win.get("kCGWindowBounds") or {}
            w = float(bounds.get("Width") or 0)
            h = float(bounds.get("Height") or 0)
            if owner == "Google Chrome" and layer == 0 and w > 0 and h > 0:
                count += 1
        return count
    except Exception:
        return None


def snapshot() -> dict:
    idle = hid_idle_seconds()
    locked = screen_locked()
    front = frontmost_app()
    focused = focused_window_title()
    mouse = mouse_position()
    chrome = personal_chrome_windows()
    # /usr/bin/python3 often lacks Quartz bindings. One Swift probe fills gaps
    # without AppleScript and without activating any app.
    need_swift = (
        not (front.get("name"))
        or not focused
        or mouse.get("x") is None
        or chrome is None
        or locked is None
    )
    if need_swift and not _injected_probes():
        swift = _swift_snapshot()
        if not front.get("name") and swift.get("frontmost"):
            front = swift["frontmost"]
        if not focused and "focused_window" in swift:
            focused = swift["focused_window"]
        if mouse.get("x") is None and swift.get("mouse"):
            mouse = swift["mouse"]
        if chrome is None and "chrome_windows" in swift:
            chrome = swift["chrome_windows"]
        if locked is None and "locked" in swift:
            locked = swift["locked"]
    return {
        "checked": time.strftime("%Y-%m-%d %H:%M:%S ET", time.localtime()),
        "hid_idle_seconds": None if idle is None else round(idle, 3),
        "locked": locked,
        "frontmost": front.get("name") or "",
        "frontmost_bundle": front.get("bundle") or "",
        "focused_window": focused,
        "mouse": mouse,
        "clipboard_hash": clipboard_hash(),
        "chrome_windows": chrome,
    }



# t1830u (Dec 1 2026): Rodney's Zoom call ran 30+ min past its calendar slot and
# meeting_guard resumed the screen lane at 4:36 PM ET; screen.sh then launched
# T-1284/T-1285/T-1286 while his camera and mic were live (HID idle was >120s
# because he was talking, not typing). Live-call detection, zero AI, no new OS
# permission: (1) Control Center sensor-indicator log (the green/orange dot
# source) -> latest attribution set containing [mic] or [cam]; (2) pmset
# assertions from coreaudiod input contexts or call apps. [scr] (our own screen
# capture) never counts. Cached briefly so screen.sh polling stays cheap.
LIVE_CALL_CACHE_SEC = 30
_CALL_APPS = re.compile(r"zoom|facetime|avconferenced|teams|webex|webrtc|meet\.google|huddle", re.I)
_NON_CALL_MIC = re.compile(r"wispr|superwhisper|macwhisper|whisper|dictation|siri|voice ?memos?|granola|audio hijack|loopback", re.I)
_SENSOR_PRED = ('subsystem == "com.apple.controlcenter" AND category == "sensor-indicators" '
                'AND eventMessage CONTAINS "Sorted active attributions"')


def parse_sensor_attributions(log_text: str) -> dict:
    """Latest Control Center attribution set -> {'known', 'live', 'apps'}."""
    last = ""
    for line in (log_text or "").splitlines():
        if "Sorted active attributions" in line:
            last = line
    if not last:
        return {"known": False, "live": False, "apps": []}
    hits = re.findall(r"\[(mic|cam)\]\s*([^,\]\[]+)", last)
    # COS-284 (Dec 4 2026): Rodney's own voice dictation (Wispr Flow) holds the mic open and was keeping the
    # meeting hold alive long after the Zoom call ended. Dictation and recorder apps are never a live call.
    ignored = sorted({f"{kind}:{name.strip()}" for kind, name in hits if _NON_CALL_MIC.search(name)})
    hits = [(kind, name) for kind, name in hits if not _NON_CALL_MIC.search(name)]
    apps = sorted({f"{kind}:{name.strip()}" for kind, name in hits})
    return {"known": True, "live": bool(hits), "apps": apps, "ignored": ignored}


def parse_pmset_call(pmset_text: str) -> list:
    """pmset -g assertions lines that only exist while a call or mic input is live."""
    found = []
    for line in (pmset_text or "").splitlines():
        low = line.lower()
        if "coreaudiod" in low and "input.context" in low:
            found.append("coreaudiod-mic-input")
        elif re.search(r"pid \d+\(([^)]*)\)", line):
            owner = re.search(r"pid \d+\(([^)]*)\)", line).group(1)
            if _CALL_APPS.search(owner) or (("webrtc" in low) or ("call" in low and "chrome" in low)):
                found.append("assertion:" + owner.strip())
    return sorted(set(found))


def _live_cache_path() -> Path:
    return queue_path() / "state" / "live_call.json"


def live_call(log_text=None, pmset_text=None, use_cache=True) -> dict:
    """{'live': bool, 'signals': [...], 'known': bool}. Zero AI, fail-open only in tests."""
    inj = _injected_probes()
    if "live_call" in inj:
        live = bool(inj.get("live_call"))
        return {"live": live, "signals": ["injected"] if live else [], "known": True}
    if log_text is None and pmset_text is None and os.environ.get("AQ_TEST_NO_IMSG") == "1":
        return {"live": False, "signals": [], "known": False, "sandbox": True}
    live_read = log_text is None and pmset_text is None
    cache = _live_cache_path()
    if live_read and use_cache:
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if time.time() - float(data.get("checked_epoch", 0)) < LIVE_CALL_CACHE_SEC:
                return data
        except (OSError, ValueError, TypeError):
            pass
    sensor = {"known": False, "live": False, "apps": []}
    if log_text is not None:
        sensor = parse_sensor_attributions(log_text)
    elif live_read:
        for window in ("30m", "12h"):
            try:
                proc = subprocess.run(["/usr/bin/log", "show", "--last", window, "--style", "compact",
                                       "--predicate", _SENSOR_PRED],
                                      capture_output=True, text=True, timeout=25)
                sensor = parse_sensor_attributions(proc.stdout or "")
            except (OSError, subprocess.TimeoutExpired):
                sensor = {"known": False, "live": False, "apps": []}
            if sensor["known"]:
                break
    if pmset_text is None and live_read:
        try:
            pmset_text = subprocess.run(["/usr/bin/pmset", "-g", "assertions"], capture_output=True,
                                        text=True, timeout=5).stdout or ""
        except (OSError, subprocess.TimeoutExpired):
            pmset_text = ""
    pm = parse_pmset_call(pmset_text or "")
    if sensor.get("known") and sensor.get("ignored") and not sensor.get("live"):
        # The only mic user is dictation or a recorder, so the generic coreaudiod input assertion is not a call.
        pm = [x for x in pm if x != "coreaudiod-mic-input"]
    signals = list(sensor["apps"]) + pm
    out = {"live": bool(sensor["live"] or pm), "signals": signals,
           "known": bool(sensor["known"] or pmset_text), "checked_epoch": time.time()}
    if live_read:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_suffix(".tmp")
            tmp.write_text(json.dumps(out), encoding="utf-8")
            os.replace(tmp, cache)
        except OSError:
            pass
    return out


MEETING_RESUME_IDLE_SEC = 180


def resume_gate(idle_sec=None, probes=None) -> dict:
    """May a meeting hold end? Only if no live call AND Rodney idle >= 180s (t1830u)."""
    threshold = int(idle_sec or os.environ.get("MEETING_RESUME_IDLE_SEC") or MEETING_RESUME_IDLE_SEC)
    if probes:
        call = {"live": bool(probes.get("live_call")), "signals": ["injected"] if probes.get("live_call") else []}
        idle = probes.get("hid_idle_seconds")
    else:
        inj = _injected_probes()
        if os.environ.get("AQ_TEST_NO_IMSG") == "1" and not inj:
            return {"ok": True, "reason": "test-sandbox", "idle_seconds": None, "threshold": threshold, "signals": []}
        call = live_call()
        idle = hid_idle_seconds()
    try:
        idle = None if idle is None else float(idle)
    except (TypeError, ValueError):
        idle = None
    if call.get("live"):
        return {"ok": False, "reason": "live-call", "idle_seconds": idle, "threshold": threshold, "signals": call.get("signals", [])}
    if idle is None:
        return {"ok": False, "reason": "idle-unknown", "idle_seconds": None, "threshold": threshold, "signals": []}
    if idle < threshold:
        return {"ok": False, "reason": "human-active", "idle_seconds": idle, "threshold": threshold, "signals": []}
    return {"ok": True, "reason": "clear", "idle_seconds": idle, "threshold": threshold, "signals": []}


def assess(idle_sec=None, probes=None) -> dict:
    """Decide whether GUI work may start. probes= overrides live reads (tests)."""
    threshold = idle_threshold(idle_sec)
    force = _force_mode()
    if force in ("active", "busy"):
        return {"ok": False, "reason": "active", "forced": True, "idle_seconds": 0, "threshold": threshold, "locked": False}
    if force in ("locked", "lock"):
        return {"ok": False, "reason": "locked", "forced": True, "idle_seconds": 0, "threshold": threshold, "locked": True}
    if force in ("idle", "allow"):
        return {"ok": True, "reason": "idle", "forced": True, "idle_seconds": threshold, "threshold": threshold, "locked": False}
    if probes is None and os.environ.get("AQ_TEST_NO_IMSG") == "1" and not _injected_probes():
        # Regression sandbox has no desktop. Do not fail-closed and stall screen tests.
        return {"ok": True, "reason": "test-sandbox", "forced": False, "idle_seconds": None, "threshold": threshold, "locked": False}

    if probes:
        locked = bool(probes.get("locked"))
        idle = probes.get("hid_idle_seconds")
        try:
            idle = None if idle is None else float(idle)
        except (TypeError, ValueError):
            idle = None
    else:
        locked = screen_locked()
        idle = hid_idle_seconds()

    if locked is True:
        return {"ok": False, "reason": "locked", "forced": False, "idle_seconds": idle, "threshold": threshold, "locked": True}
    # t1830u: never start GUI work while Rodney's camera or mic is live (call overran its calendar slot).
    call = {"live": bool(probes.get("live_call"))} if probes else live_call()
    if call.get("live"):
        return {"ok": False, "reason": "live-call", "forced": False, "idle_seconds": idle, "threshold": threshold,
                "locked": bool(locked), "signals": call.get("signals", [])}
    if idle is None:
        # Fail closed: if we cannot tell, do not steal the desktop.
        return {"ok": False, "reason": "unknown", "forced": False, "idle_seconds": None, "threshold": threshold, "locked": bool(locked)}
    if idle < threshold:
        return {"ok": False, "reason": "active", "forced": False, "idle_seconds": idle, "threshold": threshold, "locked": bool(locked)}
    return {"ok": True, "reason": "idle", "forced": False, "idle_seconds": idle, "threshold": threshold, "locked": bool(locked)}


def must_queue(queue=None, idle_sec=None, probes=None) -> bool:
    """True if a GUI job must wait. queue is accepted for call-site convenience."""
    del queue
    return not assess(idle_sec=idle_sec, probes=probes)["ok"]


def allow_gui(queue=None, idle_sec=None, probes=None) -> bool:
    return not must_queue(queue=queue, idle_sec=idle_sec, probes=probes)


# ---------------------------------------------------------------------------
# Lint: new unguarded GUI primitives fail the test suite
# ---------------------------------------------------------------------------

_GUI_TOKEN = re.compile(
    r"\bosascript\b|\bcliclick\b|\bpbcopy\b|\bpbpaste\b|\bpeekaboo\b|"
    r"\bactivate\b|CGEvent\(|tell application",
    re.I,
)
_SCAN_ROOTS = ("tools",)
_SKIP_NAME_PARTS = (".bak",)
_SKIP_FILES = {
    "tools/desktop_guard.py",
    "tools/test_desktop_guard.py",
    "tools/desktop_guard_live_test.sh",
}
_TEST_NAME_RE = re.compile(r"(^test_)|(_test\.py$)")


def _strip_comments(path: Path, text: str) -> str:
    if path.suffix == ".py":
        text = re.sub(r"(?m)^\s*#.*$", "", text)
        text = re.sub(r'(?s)""".*?"""', "", text)
        text = re.sub(r"(?s)'''.*?'''", "", text)
    elif path.suffix in (".sh", ""):
        text = re.sub(r"(?m)^\s*#.*$", "", text)
    elif path.suffix == ".swift":
        text = re.sub(r"(?m)^\s*//.*$", "", text)
    return text


def _open_steals_focus(text: str) -> bool:
    for line in text.splitlines():
        if not re.search(r"\bopen\b", line):
            continue
        if re.search(r"\bopen\b.*\s-a\s", line) and not re.search(r"\s-g\b", line):
            return True
    return False


def iter_scan_files(root: Path):
    for rel in _SCAN_ROOTS:
        base = root / rel
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix not in (".py", ".sh", ".swift", ".mjs"):
                continue
            if any(part.startswith("bak-") or part == "__pycache__" for part in path.parts):
                continue
            if any(s in path.name for s in _SKIP_NAME_PARTS):
                continue
            yield path
    for path in root.glob("*"):
        if path.is_file() and path.suffix in (".py", ".sh"):
            if any(s in path.name for s in _SKIP_NAME_PARTS):
                continue
            yield path


def lint_unguarded(root: Path | None = None) -> list:
    root = Path(root or queue_path())
    findings = []
    for path in iter_scan_files(root):
        rel = str(path.relative_to(root)).replace("\\", "/")
        if rel in _SKIP_FILES or rel in ALLOWLIST:
            continue
        if path.parent.name == "tools" and _TEST_NAME_RE.search(path.name):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        body = _strip_comments(path, text)
        has_token = bool(_GUI_TOKEN.search(body)) or _open_steals_focus(body)
        if not has_token:
            continue
        if "desktop_guard" in text:
            continue
        findings.append({"file": rel, "reason": "unguarded GUI primitive"})
    return findings


# Mid-job yield (t1107u follow-up, Nov 21 2026): a screen.sh job that
# started after the idle gate can still collide if Rodney comes back.
# The runner polls HIDIdleTime every 1-2 seconds. Real user input (an
# idle reset after a quiet stretch, not caused by the agent) stops the
# agent's input immediately, leaves his foreground app alone, and parks
# the ticket to resume at the next idle window. This is not a failure.
YIELD_HID_THRESHOLD = 0.75
AGENT_GRACE_SEC = 2.5
QUIET_BEFORE_USER_SEC = 2.0
CRITICAL_STALE_SEC = 90
YIELD_POLL_SEC = 1.5
YIELD_EXIT = 75
AGENT_INPUT_NAME = ".agent_input"
CRITICAL_NAME = ".desktop_critical"
YIELD_MD = "YIELD.md"
YIELD_PREV = "YIELD.prev.md"
YIELD_COUNT_NAME = "YIELD_COUNT"
CHECKPOINT_NAME = "CHECKPOINT.md"
_AGENT_HELPER_RE = re.compile(
    r"(click\.swift|peekaboo|cliclick|dwyw-macos-helper|\bosascript\b)", re.I
)


def _task_file(directory, name: str) -> Path:
    return Path(directory).expanduser().resolve() / name


def note_agent_input(directory, now=None) -> None:
    """Record that the agent just generated input, so HID resets are ignored briefly."""
    ts = time.time() if now is None else now
    path = _task_file(directory, AGENT_INPUT_NAME)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(f"{ts}\n", encoding="utf-8")
    tmp.replace(path)


def agent_input_age(directory, now=None):
    """Seconds since the last note_agent_input stamp, or None if never stamped."""
    path = _task_file(directory, AGENT_INPUT_NAME)
    if not path.is_file():
        return None
    stamped = None
    try:
        line = path.read_text(encoding="utf-8").strip().splitlines()[0]
        stamped = float(line)
    except (OSError, ValueError, IndexError):
        try:
            stamped = path.stat().st_mtime
        except OSError:
            return None
    return (time.time() if now is None else now) - stamped


def critical_enter(directory, reason="apply-submit", now=None, stale_after=CRITICAL_STALE_SEC) -> None:
    """Hold yield during the apply window after the last duplicate check, through the submit click."""
    started = time.time() if now is None else now
    payload = {
        "reason": reason or "apply-submit",
        "started": started,
        "stale_after": float(stale_after if stale_after is not None else CRITICAL_STALE_SEC),
    }
    path = _task_file(directory, CRITICAL_NAME)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    tmp.replace(path)


def critical_leave(directory) -> None:
    path = _task_file(directory, CRITICAL_NAME)
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def critical_state(directory, now=None) -> dict:
    path = _task_file(directory, CRITICAL_NAME)
    if not path.is_file():
        return {"active": False, "stale": False, "reason": ""}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        started = float(data.get("started") or 0)
        stale_after = float(data.get("stale_after") or CRITICAL_STALE_SEC)
        reason = str(data.get("reason") or "")
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {"active": False, "stale": True, "reason": "unreadable"}
    age = (time.time() if now is None else now) - started
    if age > stale_after:
        return {"active": False, "stale": True, "reason": reason}
    return {"active": True, "stale": False, "reason": reason}


def yield_count(directory) -> int:
    path = Path(directory) / YIELD_COUNT_NAME
    if not path.is_file():
        return 0
    try:
        return int(path.read_text(encoding="utf-8").strip().split()[0])
    except (OSError, ValueError, IndexError):
        return 0


def bump_yield_count(directory) -> int:
    n = yield_count(directory) + 1
    path = Path(directory) / YIELD_COUNT_NAME
    path.write_text(f"{n}\n", encoding="utf-8")
    return n


def launch_key_with_yield(base_key: str, directory) -> str:
    """Keep the attempt number, but make the dispatch launch key unique after a yield.

    First launch uses the normal key (T-123 or T-123.a2). After the nth yield
    the resume key is that key plus .yN, so launched.tsv does not block the
    resume and ATTEMPT is not incremented.
    """
    n = yield_count(directory)
    if n <= 0:
        return base_key
    return f"{base_key}.y{n}"


def rotate_yield_marker(directory) -> None:
    """Move a previous YIELD.md aside so a later crash is not treated as a new yield."""
    path = Path(directory) / YIELD_MD
    if not path.is_file():
        return
    try:
        path.replace(Path(directory) / YIELD_PREV)
    except OSError:
        try:
            path.unlink()
        except OSError:
            pass


def write_yield_marker(directory, reason="user_input", hid_idle=None, now=None) -> Path:
    n = bump_yield_count(directory)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    hid = "" if hid_idle is None else hid_idle
    body = (
        f"yielded at {stamp}\n"
        f"reason={reason}\n"
        f"hid_idle={hid}\n"
        f"yield_count={n}\n"
        "resume=next_idle_window\n"
        "do_not_fail=1\n"
    )
    path = Path(directory) / YIELD_MD
    path.write_text(body, encoding="utf-8")
    ck = Path(directory) / CHECKPOINT_NAME
    try:
        with ck.open("a", encoding="utf-8") as fh:
            fh.write(f"\n## yield {stamp}\n{body}")
    except OSError:
        pass
    return path


def agent_helpers_running(pgid) -> bool:
    """True if the job process group still has a synthetic-input helper running."""
    if not pgid:
        return False
    try:
        out = subprocess.check_output(
            ["ps", "-o", "pid=,command=", "-g", str(int(pgid))],
            text=True, timeout=2,
        )
    except (OSError, ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False
    return any(_AGENT_HELPER_RE.search(line) for line in out.splitlines())


def should_yield(
    *,
    hid_idle,
    prev_hid_idle,
    agent_age,
    critical_active,
    force=None,
    leaving_critical=False,
) -> str:
    """Pure mid-job decision: 'no', 'yield', or 'defer_critical'."""
    force = (force or "").strip().lower() or None
    if force == "no":
        return "no"
    if critical_active:
        return "defer_critical"
    if force == "yield":
        return "yield"
    if leaving_critical and hid_idle is not None and hid_idle <= YIELD_HID_THRESHOLD:
        # Submit finished; Rodney is at the Mac. Yield now even if HID stayed low
        # during the critical window.
        return "yield"
    if agent_age is not None and agent_age < AGENT_GRACE_SEC:
        return "no"
    if hid_idle is None:
        return "no"
    if hid_idle <= YIELD_HID_THRESHOLD:
        if prev_hid_idle is None or prev_hid_idle >= QUIET_BEFORE_USER_SEC:
            return "yield"
    return "no"


def poll_yield(
    directory,
    prev_hid_idle,
    now=None,
    last_decision=None,
    pgid=None,
    probes=None,
):
    """Live (or probe) mid-job poll. Returns (decision, hid_idle).

    In the regression sandbox, do not read live HID and do not yield unless
    DESKTOP_YIELD_FORCE or probes are set.
    """
    force = os.environ.get("DESKTOP_YIELD_FORCE", "").strip().lower() or None
    injected = probes if probes is not None else _injected_probes()
    if (
        os.environ.get("AQ_TEST_NO_IMSG") == "1"
        and not force
        and not injected
    ):
        return "no", prev_hid_idle

    if injected and "hid_idle_seconds" in injected:
        try:
            hid = None if injected["hid_idle_seconds"] is None else float(injected["hid_idle_seconds"])
        except (TypeError, ValueError):
            hid = None
    elif force:
        hid = prev_hid_idle
    else:
        hid = hid_idle_seconds()

    if pgid and agent_helpers_running(pgid):
        note_agent_input(directory, now=now)
    crit = critical_state(directory, now=now)
    age = agent_input_age(directory, now=now)
    leaving = (last_decision == "defer_critical") and not crit["active"]
    decision = should_yield(
        hid_idle=hid,
        prev_hid_idle=prev_hid_idle,
        agent_age=age,
        critical_active=crit["active"],
        force=force,
        leaving_critical=leaving,
    )
    return decision, hid


def _print_json(data):

    print(json.dumps(data, indent=2, sort_keys=True))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="desktop_guard.py")
    ap.add_argument(
        "command",
        choices=(
            "check", "snapshot", "lint", "assess",
            "note-input", "critical-enter", "critical-leave", "yield-decide",
            "live-call", "resume-gate",
        ),
    )
    ap.add_argument("--idle-sec", type=int, default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--root", default="")
    ap.add_argument("--queue", default="")
    ap.add_argument("--dir", default="")
    ap.add_argument("--reason", default="apply-submit")
    args = ap.parse_args(argv)
    if args.queue:
        os.environ["AGENT_QUEUE"] = args.queue
    directory = Path(args.dir).expanduser() if args.dir else Path.cwd()
    if args.command == "live-call":
        res = live_call(use_cache=False)
        _print_json(res)
        return 0 if res.get("live") else 1
    if args.command == "resume-gate":
        res = resume_gate(idle_sec=args.idle_sec)
        _print_json(res)
        return 0 if res.get("ok") else 1
    if args.command == "note-input":
        note_agent_input(directory)
        return 0
    if args.command == "critical-enter":
        critical_enter(directory, reason=args.reason)
        return 0
    if args.command == "critical-leave":
        critical_leave(directory)
        return 0
    if args.command == "yield-decide":
        decision, hid = poll_yield(directory, None)
        payload = {"decision": decision, "hid_idle": hid}
        if args.json:
            _print_json(payload)
        else:
            print(f"{decision} hid={hid}")
        return 0 if decision != "yield" else YIELD_EXIT
    if args.command == "snapshot":
        snap = snapshot()
        if args.json:
            _print_json(snap)
        else:
            mouse = snap.get("mouse") or {}
            print(
                f"checked={snap['checked']} idle={snap['hid_idle_seconds']} "
                f"locked={snap['locked']} frontmost={snap['frontmost']!r} "
                f"window={snap['focused_window']!r} mouse={mouse.get('x')},{mouse.get('y')} "
                f"clip={snap['clipboard_hash'][:12]} chrome_windows={snap['chrome_windows']}"
            )
        return 0
    if args.command == "lint":
        findings = lint_unguarded(Path(args.root) if args.root else queue_path())
        if args.json:
            _print_json({"ok": not findings, "findings": findings})
        else:
            if not findings:
                print("OK: no unguarded GUI primitives")
            else:
                for item in findings:
                    print(f"UNGUARDED {item['file']}: {item['reason']}")
        return 0 if not findings else 1
    result = assess(idle_sec=args.idle_sec if args.idle_sec is not None else threshold_for(args.dir or None))
    if args.json or args.command == "assess":
        _print_json(result)
    else:
        state = "ALLOW" if result["ok"] else "QUEUE"
        print(
            f"{state} reason={result['reason']} idle={result['idle_seconds']} "
            f"threshold={result['threshold']} locked={result['locked']}"
        )
    return EXIT_IDLE if result["ok"] else EXIT_QUEUE


if __name__ == "__main__":
    raise SystemExit(main())
