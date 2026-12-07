#!/usr/bin/env python3
"""Check that every living doc was updated since the last 8:30 PM or 5:00 AM checkpoint.

Uses Drive modifiedTime, Linear updatedAt, Sheet rows dated after the checkpoint,
and Mini file mtimes, through whatever access the Mini already has
(GOOGLE_SHEETS_ACCESS_TOKEN / GOOGLE_DRIVE_ACCESS_TOKEN / GOOGLE_ACCESS_TOKEN
or a runtime helper / chmod 600 token file; LINEAR_API_KEY / LINEAR_KEY
or ~/agent-queue/.linear-api-key). Prints a per-doc PASS/STALE/ERROR line and exits
nonzero if any doc is stale or unchecked.

A skipped doc is a system failure (Rodney, Nov 20 2026 8:48 PM ET).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
CHECKPOINT_EVENING = dt.time(20, 30)
CHECKPOINT_MORNING = dt.time(5, 0)

LINEAR_DELEGATION_ID = "b30d454c-9136-4780-abc9-6a78035e06ad"
GDOC_DELEGATION = "EXAMPLE_DOC_ID_02"
GDOC_LEARNING = "1vOHt5GWtAQiwAsisYyTJW09ZJZQd7fE_nHVP3kt2Avg"
GDOC_LESSONS = "1dxdpw_eSLE6xQFQVlCZgY1izapfb7BePNcFhP_G4K48"
SHEET_BOARD = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
SHEET_DISTRIBUTION = "18ssZMKlLvHPJ1_ao1IvEwHx3-RZCVRxe3VzBWpluQN0"
SHEET_JOBS = "EXAMPLE_DOC_ID_01"
PROOF_SHEET = "11KE5RspPIfF3yYsS9uAqFtDMhq0aaPMWtg2GN5qi1GQ"

LINKS = {
    "linear-delegation": "https://linear.app/incomelab/document/delegation-log-b0a0d71fca7a",
    "gdoc-delegation": f"https://docs.google.com/document/d/{GDOC_DELEGATION}/edit",
    "gdoc-learning": f"https://docs.google.com/document/d/{GDOC_LEARNING}/edit",
    "gdoc-lessons": f"https://docs.google.com/document/d/{GDOC_LESSONS}/edit",
    "task-board": f"https://docs.google.com/spreadsheets/d/{SHEET_BOARD}/edit",
    "needs-rodney": f"https://docs.google.com/spreadsheets/d/{SHEET_BOARD}/edit#gid=2035632749",
    "distribution-log": f"https://docs.google.com/spreadsheets/d/{SHEET_DISTRIBUTION}/edit",
    "jobs-sheet": f"https://docs.google.com/spreadsheets/d/{SHEET_JOBS}/edit",
    "mini-files": "file:///Users/exampleowner/agent-queue/LESSONS.md",
}

DATE_RE = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2})(?:[ T](?P<time>\d{1,2}:\d{2}(?::\d{2})?))?(?:\s*(?P<tz>ET|EST|EDT|Z|UTC))?"
)


def now_et(now: dt.datetime | None = None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(tz=ET)
    if now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now.astimezone(ET)


def last_checkpoint(now: dt.datetime | None = None) -> dt.datetime:
    """Most recent 8:30 PM or 5:00 AM ET checkpoint at or before now."""
    when = now_et(now)
    t = when.timetz().replace(tzinfo=None)
    day = when.date()
    if t >= CHECKPOINT_EVENING:
        return dt.datetime.combine(day, CHECKPOINT_EVENING, tzinfo=ET)
    if t >= CHECKPOINT_MORNING:
        return dt.datetime.combine(day, CHECKPOINT_MORNING, tzinfo=ET)
    return dt.datetime.combine(day - dt.timedelta(days=1), CHECKPOINT_EVENING, tzinfo=ET)


def _secret_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _mint_google_token(queue: Path) -> str:
    """Use an existing Mini helper, if present, to mint a Google access token at run time.

    The helper must print only the token on stdout. Never log that stdout.
    """
    import subprocess

    for rel in ("tools/google_access_token.sh", "tools/mint_google_token.sh"):
        helper = queue / rel
        if not helper.is_file() or not os.access(helper, os.X_OK):
            continue
        try:
            proc = subprocess.run(
                [str(helper)],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
            if lines:
                return lines[0]
    return ""


def google_token(queue: Path | None = None) -> str:
    """Same source order the Mini sheet tools use: process env, then a runtime helper, then a chmod 600 file.

    distribution_log and refresh_jobs_export read GOOGLE_SHEETS_ACCESS_TOKEN only.
    There is no gcloud/oauth mint helper on the Mini today; when one is added at
    tools/google_access_token.sh or tools/mint_google_token.sh, this calls it.
    A file at $GOOGLE_SHEETS_TOKEN_FILE or queue/.google-sheets-token is the
    file-based fallback, matching .linear-api-key. Tokens are never read from
    LaunchAgent plists.
    """
    env = (
        os.environ.get("GOOGLE_SHEETS_ACCESS_TOKEN")
        or os.environ.get("GOOGLE_DRIVE_ACCESS_TOKEN")
        or os.environ.get("GOOGLE_ACCESS_TOKEN")
        or ""
    ).strip()
    if env:
        return env
    q = Path(queue or os.environ.get("AGENT_QUEUE") or (Path.home() / "agent-queue"))
    minted = _mint_google_token(q)
    if minted:
        return minted
    candidates = []
    path_env = (os.environ.get("GOOGLE_SHEETS_TOKEN_FILE") or "").strip()
    if path_env:
        candidates.append(Path(path_env).expanduser())
    candidates.extend([q / ".google-sheets-token", q / ".google-access-token"])
    for path in candidates:
        tok = _secret_file(path)
        if tok:
            return tok
    return ""


def linear_token(queue: Path | None = None) -> str:
    env = (os.environ.get("LINEAR_API_KEY") or os.environ.get("LINEAR_KEY") or "").strip()
    if env:
        return env
    path = Path(queue or Path.home() / "agent-queue") / ".linear-api-key"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def parse_iso(value: str) -> dt.datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(ET)


def parse_cell_timestamps(text: str) -> list[dt.datetime]:
    found: list[dt.datetime] = []
    iso = parse_iso(text)
    if iso is not None:
        found.append(iso)
    for match in DATE_RE.finditer(text or ""):
        date_s = match.group("date")
        time_s = match.group("time")
        try:
            day = dt.date.fromisoformat(date_s)
        except ValueError:
            continue
        if time_s:
            parts = [int(p) for p in time_s.split(":")]
            while len(parts) < 3:
                parts.append(0)
            stamp = dt.datetime.combine(day, dt.time(*parts), tzinfo=ET)
        else:
            # A date with no time is only enough for a later calendar day.
            stamp = dt.datetime.combine(day, dt.time(0, 0), tzinfo=ET)
            found.append(stamp)
            continue
        found.append(stamp)
    return found


def fresh_from_timestamps(stamps: list[dt.datetime], checkpoint: dt.datetime) -> bool:
    for stamp in stamps:
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=ET)
        if stamp.time() == dt.time(0, 0) and stamp.date() > checkpoint.date():
            return True
        if stamp >= checkpoint:
            return True
    return False


def _urlopen_json(url: str, token: str, data: bytes | None = None, timeout: int = 30,
                  urlopen_fn=None) -> dict:
    opener = urlopen_fn or urllib.request.urlopen
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with opener(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {exc.code} {body}") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{type(exc).__name__}: {exc}") from None


def drive_modified_time(file_id: str, token: str, urlopen_fn=None) -> dt.datetime:
    url = (
        "https://www.googleapis.com/drive/v3/files/"
        f"{file_id}?fields=id,name,modifiedTime&supportsAllDrives=true"
    )
    payload = _urlopen_json(url, token, urlopen_fn=urlopen_fn)
    stamp = parse_iso(payload.get("modifiedTime") or "")
    if stamp is None:
        raise RuntimeError("Drive response missing modifiedTime")
    return stamp


def linear_updated_at(doc_id: str, token: str, urlopen_fn=None) -> dt.datetime:
    query = {
        "query": "query($id: String!) { document(id: $id) { id updatedAt title } }",
        "variables": {"id": doc_id},
    }
    payload = _urlopen_json(
        "https://api.linear.app/graphql",
        token,
        data=json.dumps(query).encode("utf-8"),
        urlopen_fn=urlopen_fn,
    )
    if payload.get("errors"):
        raise RuntimeError(str(payload["errors"])[:300])
    stamp = parse_iso(((payload.get("data") or {}).get("document") or {}).get("updatedAt") or "")
    if stamp is None:
        raise RuntimeError("Linear response missing document.updatedAt")
    return stamp


def sheet_values(spreadsheet_id: str, tab: str, token: str, cells: str = "A1:Z2000",
                 urlopen_fn=None) -> list[list[str]]:
    encoded_range = urllib.request.quote(f"{tab}!{cells}", safe="")
    url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{encoded_range}"
    payload = _urlopen_json(url, token, urlopen_fn=urlopen_fn)
    return payload.get("values") or []


def stamps_from_values(values: list[list[Any]]) -> list[dt.datetime]:
    stamps: list[dt.datetime] = []
    for row in values:
        for cell in row:
            if cell is None or cell == "":
                continue
            stamps.extend(parse_cell_timestamps(str(cell)))
    return stamps


def file_mtime(path: Path) -> dt.datetime:
    return dt.datetime.fromtimestamp(path.stat().st_mtime, tz=ET)


def mini_files(home: Path | None = None) -> list[Path]:
    home = Path(home or os.environ.get("HOME") or Path.home())
    return [
        home / "agent-queue" / "LESSONS.md",
        home / "agent-queue" / "TASK_RULES.md",
        home / ".codex" / "AGENTS.md",
        home / "Work" / "LEARNING_LOG.md",
    ]


def _result(key: str, status: str, detail: str, link: str | None = None) -> dict:
    return {
        "key": key,
        "name": key,
        "status": status,
        "detail": detail,
        "link": LINKS.get(key, "") if link is None else link,
    }


def check_linear(checkpoint: dt.datetime, token: str | None = None, urlopen_fn=None,
                 updated_at: dt.datetime | None = None, queue: Path | None = None,
                 key: str = "linear-delegation", doc_id: str | None = None,
                 link: str | None = None) -> dict:
    try:
        stamp = updated_at
        if stamp is None:
            tok = token if token is not None else linear_token(queue)
            if not tok:
                return _result(key, "ERROR", "no LINEAR_API_KEY", link=link)
            stamp = linear_updated_at(doc_id or LINEAR_DELEGATION_ID, tok, urlopen_fn=urlopen_fn)
        if stamp >= checkpoint:
            return _result(key, "PASS", f"updatedAt {stamp.strftime('%Y-%m-%d %H:%M ET')}", link=link)
        return _result(
            key,
            "STALE",
            f"updatedAt {stamp.strftime('%Y-%m-%d %H:%M ET')} before checkpoint {checkpoint.strftime('%Y-%m-%d %H:%M ET')}",
            link=link,
        )
    except Exception as exc:
        return _result(key, "ERROR", str(exc)[:240], link=link)


def check_drive_doc(key: str, file_id: str, checkpoint: dt.datetime, token: str | None = None,
                    urlopen_fn=None, modified: dt.datetime | None = None,
                    queue: Path | None = None, link: str | None = None) -> dict:
    try:
        stamp = modified
        if stamp is None:
            tok = token if token is not None else google_token(queue)
            if not tok:
                return _result(key, "ERROR", "no GOOGLE_SHEETS_ACCESS_TOKEN", link=link)
            stamp = drive_modified_time(file_id, tok, urlopen_fn=urlopen_fn)
        if stamp >= checkpoint:
            return _result(key, "PASS", f"modifiedTime {stamp.strftime('%Y-%m-%d %H:%M ET')}", link=link)
        return _result(
            key,
            "STALE",
            f"modifiedTime {stamp.strftime('%Y-%m-%d %H:%M ET')} before checkpoint {checkpoint.strftime('%Y-%m-%d %H:%M ET')}",
            link=link,
        )
    except Exception as exc:
        return _result(key, "ERROR", str(exc)[:240], link=link)


def check_sheet_tabs(key: str, spreadsheet_id: str, tabs: list[str], checkpoint: dt.datetime,
                     token: str | None = None, urlopen_fn=None,
                     values_by_tab: dict[str, list[list[Any]]] | None = None,
                     modified: dt.datetime | None = None,
                     queue: Path | None = None, link: str | None = None) -> dict:
    """Tab-specific freshness: a row timestamp on the named tab must be at or after the checkpoint.

    Drive modifiedTime alone is not enough when two docs share one spreadsheet
    (Tasks vs Needs Rodney).
    """
    try:
        tok = token if token is not None else google_token(queue)
        collected: list[dt.datetime] = []
        details = []
        for tab in tabs:
            if values_by_tab is not None:
                values = values_by_tab.get(tab, [])
            else:
                if not tok:
                    return _result(key, "ERROR", "no GOOGLE_SHEETS_ACCESS_TOKEN", link=link)
                values = sheet_values(spreadsheet_id, tab, tok, urlopen_fn=urlopen_fn)
            stamps = stamps_from_values(values)
            collected.extend(stamps)
            latest = max(stamps) if stamps else None
            details.append(
                f"{tab} latest={latest.strftime('%Y-%m-%d %H:%M ET') if latest else 'none'}"
            )
        if fresh_from_timestamps(collected, checkpoint):
            return _result(key, "PASS", "; ".join(details), link=link)
        if modified is not None and modified >= checkpoint and not tabs:
            return _result(key, "PASS", f"modifiedTime {modified.strftime('%Y-%m-%d %H:%M ET')}", link=link)
        return _result(
            key,
            "STALE",
            ("; ".join(details) or "no dated rows")
            + f" (checkpoint {checkpoint.strftime('%Y-%m-%d %H:%M ET')})",
            link=link,
        )
    except Exception as exc:
        return _result(key, "ERROR", str(exc)[:240], link=link)


def check_mini_files(checkpoint: dt.datetime, home: Path | None = None,
                     mtimes: dict[str, dt.datetime] | None = None,
                     paths: list[Path] | None = None, key: str = "mini-files",
                     link: str | None = None) -> dict:
    try:
        stale = []
        ok = []
        paths = list(paths) if paths is not None else mini_files(home)
        for path in paths:
            if mtimes is not None:
                if path.name not in mtimes and str(path) not in mtimes:
                    stamp = mtimes.get(path.name)
                    if stamp is None:
                        raise FileNotFoundError(str(path))
                else:
                    stamp = mtimes.get(str(path), mtimes.get(path.name))
            else:
                if not path.is_file():
                    stale.append(f"{path} missing")
                    continue
                stamp = file_mtime(path)
            label = path.name
            if stamp >= checkpoint:
                ok.append(f"{label} {stamp.strftime('%Y-%m-%d %H:%M ET')}")
            else:
                stale.append(f"{label} {stamp.strftime('%Y-%m-%d %H:%M ET')}")
        if stale:
            return _result(
                key,
                "STALE",
                "; ".join(stale) + (f" | ok: {'; '.join(ok)}" if ok else ""),
                link=link,
            )
        return _result(key, "PASS", "; ".join(ok), link=link)
    except Exception as exc:
        return _result(key, "ERROR", str(exc)[:240], link=link)


SOURCES_REL = Path("docs") / "SOURCES.tsv"

HOOK_MODIFIED = {
    "gdoc-delegation": "gdoc_delegation_modified",
    "gdoc-learning": "gdoc_learning_modified",
    "gdoc-lessons": "gdoc_lessons_modified",
}


def default_sources() -> list[dict]:
    return [
        {"key": "gdoc-delegation", "kind": "gdoc", "id": GDOC_DELEGATION,
         "link": LINKS["gdoc-delegation"]},
        {"key": "gdoc-learning", "kind": "gdoc", "id": GDOC_LEARNING,
         "link": LINKS["gdoc-learning"]},
        {"key": "gdoc-lessons", "kind": "gdoc", "id": GDOC_LESSONS,
         "link": LINKS["gdoc-lessons"]},
        {"key": "task-board", "kind": "sheet", "id": SHEET_BOARD,
         "tabs": ["Tasks", "Open Items"], "link": LINKS["task-board"]},
        {"key": "needs-rodney", "kind": "sheet", "id": SHEET_BOARD,
         "tabs": ["Needs Rodney"], "link": LINKS["needs-rodney"]},
        {"key": "distribution-log", "kind": "sheet", "id": SHEET_DISTRIBUTION,
         "tabs": ["Log"], "link": LINKS["distribution-log"]},
        {"key": "jobs-sheet", "kind": "sheet", "id": SHEET_JOBS,
         "tabs": ["Jobs", "Metrics"], "link": LINKS["jobs-sheet"]},
        {"key": "mini-files", "kind": "files", "link": LINKS["mini-files"]},
    ]


def parse_checkpoint_arg(value: str) -> dt.datetime:
    raw = (value or "").strip()
    if not raw:
        raise ValueError("empty checkpoint")
    raw = re.sub(r"\s*(ET|EST|EDT)$", "", raw, flags=re.I).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return dt.datetime.strptime(raw, fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    parsed = parse_iso(value)
    if parsed is None:
        raise ValueError(f"unrecognized checkpoint: {value}")
    return parsed.astimezone(ET)


def parse_sources_tsv(path: Path, home: Path | None = None) -> list[dict]:
    import csv
    home = Path(home or os.environ.get("HOME") or Path.home())
    text = path.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not lines:
        raise ValueError(f"{path} has no source rows")
    reader = csv.DictReader(lines, delimiter="\t")
    if not reader.fieldnames:
        raise ValueError(f"{path} is missing a header row")
    fields = {name.strip().lower(): name for name in reader.fieldnames if name and name.strip()}
    if "key" not in fields or "kind" not in fields:
        raise ValueError(f"{path} must have key and kind columns")
    sources: list[dict] = []
    for row in reader:
        key = (row.get(fields["key"]) or "").strip()
        kind = (row.get(fields["kind"]) or "").strip().lower()
        if not key or not kind:
            continue
        def col(*names: str) -> str:
            for name in names:
                if name in fields:
                    return (row.get(fields[name]) or "").strip()
            return ""
        src: dict = {"key": key, "kind": kind, "id": col("id", "doc_id", "spreadsheet_id"),
                     "link": col("link", "url")}
        tabs = col("tabs")
        if tabs:
            src["tabs"] = [part.strip() for part in re.split(r"[,|]", tabs) if part.strip()]
        files = col("files", "paths")
        if files:
            parsed_paths = []
            for part in re.split(r"[|,]", files):
                part = part.strip()
                if not part:
                    continue
                parsed_paths.append(Path(part).expanduser() if part.startswith("/") or part.startswith("~") else home / part)
            src["files"] = parsed_paths
        sources.append(src)
    if not sources:
        raise ValueError(f"{path} has no usable source rows")
    return sources


def load_sources(queue: Path | None, hooks: dict | None = None,
                 home: Path | None = None) -> tuple[list[dict], str]:
    hooks = hooks or {}
    if hooks.get("sources"):
        sources, origin = list(hooks["sources"]), "hooks"
    elif queue is not None:
        path = Path(queue) / SOURCES_REL
        if path.is_file():
            sources, origin = parse_sources_tsv(path, home=home), str(path)
        else:
            sources, origin = default_sources(), "builtin"
    else:
        sources, origin = default_sources(), "builtin"
    # Rodney, Nov 20 2026 9:17 PM ET: do not use Linear in the freshness checker.
    sources = [
        src for src in sources
        if (src.get("kind") or "").lower() != "linear" and src.get("key") != "linear-delegation"
    ]
    return sources, origin



CODEX_BIN = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
# Cheapest model that can drive the signed-in Google Drive plugin. ChatGPT-account Codex on this Mini rejected cheaper mini ids (gpt-4.1-mini, gpt-5.4-mini).
# gpt-6.2-sol is the cheapest id that has been verified to run. Override with DOCS_FRESHNESS_CODEX_MODEL.
DEFAULT_CODEX_MODEL = "gpt-6.2-sol"
CODEX_SNAPSHOT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["sources"],
    "properties": {
        "sources": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["key", "modified_time", "tabs", "error"],
                "properties": {
                    "key": {"type": "string"},
                    "modified_time": {"type": "string"},
                    "tabs": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "latest"],
                            "properties": {
                                "name": {"type": "string"},
                                "latest": {"type": "string"},
                            },
                        },
                    },
                    "error": {"type": "string"},
                },
            },
        }
    },
}


def _hooks_have_google_stamps(hooks: dict) -> bool:
    if hooks.get("values_by_tab"):
        return True
    return any(hooks.get(name) is not None for name in HOOK_MODIFIED.values())


def parse_stamp_text(value: str) -> dt.datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    parsed = parse_iso(raw)
    if parsed is not None:
        return parsed
    try:
        return parse_checkpoint_arg(raw)
    except ValueError:
        stamps = parse_cell_timestamps(raw)
        return max(stamps) if stamps else None


def extract_json_object(text: str) -> dict | None:
    raw = (text or "").strip()
    if not raw:
        return None
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(raw[start:end + 1])
                return data if isinstance(data, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def build_codex_freshness_prompt(sources: list[dict], checkpoint: str | None = None) -> str:
    items = []
    for src in sources:
        if (src.get("kind") or "").lower() in {"files", "mini-files", "file", "linear"}:
            continue
        items.append({
            "key": src.get("key"),
            "kind": src.get("kind"),
            "id": src.get("id"),
            "link": src.get("link"),
            "tabs": src.get("tabs") or [],
        })
    payload = json.dumps({"checkpoint": checkpoint or "", "sources": items}, indent=2)
    return (
        "Read-only freshness check for Rodney's already-signed-in Google account.\n"
        "Use the installed Google Drive plugin (google-drive, google-docs, google-sheets) "
        "or Google Sheets/Docs MCP. Do not use Linear. Do not edit any file. "
        "Do not use the computer or the shared screen. Do not print tokens or file contents.\n"
        "For each Google Doc or Drive file, return its modifiedTime.\n"
        "For each Sheet tab listed, return the latest date/time stamp visible in that tab "
        "(ISO or YYYY-MM-DD HH:MM ET). If a tab has no dated row, set latest to an empty string "
        "and put a short error.\n"
        "Return ONLY JSON matching the schema, no markdown, no commentary.\n"
        "Sources:\n"
        f"{payload}\n"
    )



def sanitize_codex_error(stderr: str, stdout: str = "") -> str:
    text = (stderr or "") + "\n" + (stdout or "")
    text = re.sub(r"(ya29\.[A-Za-z0-9._-]+|Bearer [A-Za-z0-9._-]+|sk-[A-Za-z0-9._-]+)", "[redacted]", text)
    lines = [line.strip() for line in text.splitlines() if "ERROR" in line or "error" in line]
    for line in reversed(lines):
        if line:
            return line[:240]
    return ""


def fetch_codex_snapshot(
    queue: Path | None,
    sources: list[dict],
    runner=None,
    model: str | None = None,
    timeout: int = 240,
) -> dict:
    """One non-interactive Codex call that reads freshness via the signed-in Google plugin.

    Fail-closed: any error or empty payload returns {ok: False, sources: [], error: ...}.
    Never logs token values or raw plugin payloads.
    """
    model = model or os.environ.get("DOCS_FRESHNESS_CODEX_MODEL") or DEFAULT_CODEX_MODEL
    prompt = build_codex_freshness_prompt(sources)
    if runner is not None:
        try:
            payload = runner(prompt, model=model)
        except Exception as exc:
            return {"ok": False, "sources": [], "error": f"codex runner failed: {type(exc).__name__}", "model": model}
        return normalize_codex_snapshot(payload, model=model)

    # COS-42 (Nov 22 2026): monitoring must not launch into a known Codex usage limit.
    try:
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parent))
        import codex_quota as _cq
        _allowed, _why = _cq.launch_allowance(Path(queue or Path.home() / "agent-queue"))
        if _allowed == 0:
            return {"ok": False, "sources": [], "error": f"deferred: {_why}", "model": model, "deferred": True}
    except Exception:  # noqa: BLE001
        pass
    bin_path = Path(os.environ.get("DOCS_FRESHNESS_CODEX_BIN") or CODEX_BIN)
    if not bin_path.is_file():
        return {"ok": False, "sources": [], "error": "codex binary missing", "model": model}

    import subprocess
    import tempfile

    work = Path(queue or Path.home() / "agent-queue") / "tmp"
    try:
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "sources": [], "error": f"codex workdir failed: {type(exc).__name__}", "model": model}

    out_path = None
    schema_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="docs-freshness-schema-", suffix=".json", dir=work, delete=False, mode="w", encoding="utf-8") as schema_f:
            json.dump(CODEX_SNAPSHOT_SCHEMA, schema_f)
            schema_path = Path(schema_f.name)
        with tempfile.NamedTemporaryFile(prefix="docs-freshness-codex-", suffix=".json", dir=work, delete=False, mode="w", encoding="utf-8") as out_f:
            out_path = Path(out_f.name)
        for path in (schema_path, out_path):
            os.chmod(path, 0o600)
        cmd = [
            str(bin_path),
            "exec",
            "--skip-git-repo-check",
            "--ephemeral",
            "--disable", "computer_use",
            "--disable", "in_app_local_automation",
            "-s", "danger-full-access",
            "-c", 'approval_policy="never"',
            "-c", 'plugins."google-drive@openai-curated-remote"={}',
            "-m", model,
            "--output-schema", str(schema_path),
            "--output-last-message", str(out_path),
            "--color", "never",
            "-C", str(Path(queue or Path.home() / "agent-queue")),
            "--",
            prompt,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"ok": False, "sources": [], "error": f"codex exec failed: {type(exc).__name__}", "model": model}
        message = ""
        try:
            message = out_path.read_text(encoding="utf-8")
        except OSError:
            message = ""
        if proc.returncode != 0 and not message.strip():
            detail = sanitize_codex_error(proc.stderr, proc.stdout)
            err = f"codex exec exit {proc.returncode}"
            if detail:
                err = f"{err}: {detail}"
            return {"ok": False, "sources": [], "error": err, "model": model}
        return normalize_codex_snapshot(message, model=model)
    finally:
        for path in (out_path, schema_path):
            if path is not None:
                try:
                    path.unlink()
                except OSError:
                    pass


def normalize_codex_snapshot(payload, model: str | None = None) -> dict:
    if isinstance(payload, dict):
        data = payload
    else:
        data = extract_json_object(str(payload or ""))
    if not data or not isinstance(data.get("sources"), list):
        return {"ok": False, "sources": [], "error": "codex plugin returned no data", "model": model or ""}
    cleaned = []
    usable = 0
    for item in data["sources"]:
        if not isinstance(item, dict) or not item.get("key"):
            continue
        row = {"key": str(item.get("key")), "error": str(item.get("error") or "")}
        if item.get("modified_time"):
            row["modified_time"] = str(item.get("modified_time"))
        tabs = item.get("tabs") or []
        parsed_tabs = []
        if isinstance(tabs, list):
            for tab in tabs:
                if not isinstance(tab, dict) or not tab.get("name"):
                    continue
                parsed_tabs.append({"name": str(tab.get("name")), "latest": str(tab.get("latest") or "")})
        if parsed_tabs:
            row["tabs"] = parsed_tabs
        has_modified = bool(parse_stamp_text(row.get("modified_time") or ""))
        has_tab = any(parse_stamp_text(tab.get("latest") or "") for tab in parsed_tabs)
        if has_modified or has_tab:
            usable += 1
            row.pop("error", None) if not row.get("error") else None
            if not row.get("error"):
                row.pop("error", None)
        elif not row.get("error"):
            row["error"] = "codex plugin returned no data"
        cleaned.append(row)
    if usable == 0:
        return {"ok": False, "sources": cleaned, "error": "codex plugin returned no data", "model": model or ""}
    return {"ok": True, "sources": cleaned, "error": "", "model": model or ""}


def snapshot_source_error(snapshot: dict | None, src: dict) -> str | None:
    if not snapshot:
        return None
    key = src.get("key")
    kind = (src.get("kind") or "").lower()
    if kind in {"files", "mini-files", "file", "linear"}:
        return None
    if not snapshot.get("ok"):
        return snapshot.get("error") or "codex plugin returned no data"
    for item in snapshot.get("sources") or []:
        if item.get("key") != key:
            continue
        if item.get("error") and not parse_stamp_text(item.get("modified_time") or "") and not any(
            parse_stamp_text((tab or {}).get("latest") or "") for tab in (item.get("tabs") or [])
        ):
            return str(item.get("error") or "codex plugin returned no data")
        if parse_stamp_text(item.get("modified_time") or "") or any(
            parse_stamp_text((tab or {}).get("latest") or "") for tab in (item.get("tabs") or [])
        ):
            return None
        return "codex plugin returned no data"
    return "codex plugin returned no data"


def snapshot_to_hooks(snapshot: dict | None, hooks: dict) -> dict:
    out = dict(hooks or {})
    if not snapshot or not snapshot.get("ok"):
        if snapshot:
            out["codex_snapshot"] = snapshot
        return out
    out["codex_snapshot"] = snapshot
    values = dict(out.get("values_by_tab") or {})
    for item in snapshot.get("sources") or []:
        key = item.get("key")
        modified = parse_stamp_text(item.get("modified_time") or "")
        hook_name = HOOK_MODIFIED.get(key, f"{str(key).replace('-', '_')}_modified")
        if modified is not None and out.get(hook_name) is None:
            out[hook_name] = modified
        for tab in item.get("tabs") or []:
            name = tab.get("name")
            latest = parse_stamp_text(tab.get("latest") or "")
            if name and latest is not None and name not in values:
                values[name] = [[tab.get("latest")]]
    if values:
        out["values_by_tab"] = values
    return out


def ensure_google_reads(hooks: dict, sources: list[dict], queue: Path | None) -> dict:
    hooks = dict(hooks or {})
    if hooks.get("codex_snapshot") is not None:
        hooks = snapshot_to_hooks(hooks.get("codex_snapshot"), hooks)
        snap = hooks.get("codex_snapshot") or {}
        hooks["google_auth"] = "codex-plugin" if snap.get("ok") else "none"
        return hooks
    if _hooks_have_google_stamps(hooks):
        return hooks
    if google_token(queue):
        hooks["google_auth"] = "token"
        return hooks
    snapshot = hooks.get("codex_snapshot")
    if snapshot is None:
        snapshot = fetch_codex_snapshot(
            queue,
            sources,
            runner=hooks.get("codex_runner"),
            model=hooks.get("codex_model"),
        )
    hooks = snapshot_to_hooks(snapshot, hooks)
    hooks["google_auth"] = "codex-plugin" if snapshot and snapshot.get("ok") else "none"
    hooks["codex_snapshot"] = snapshot
    return hooks


def check_source(src: dict, checkpoint: dt.datetime, hooks: dict, queue: Path | None) -> dict:
    key = src["key"]
    kind = (src.get("kind") or "").lower()
    link = src.get("link") or None
    hooks = hooks or {}
    if kind == "linear":
        return check_linear(
            checkpoint,
            token=hooks.get("linear_token"),
            urlopen_fn=hooks.get("urlopen_fn"),
            updated_at=hooks.get("linear_updated_at") if key == "linear-delegation" else hooks.get(f"{key}_updated_at"),
            queue=queue,
            key=key,
            doc_id=src.get("id") or LINEAR_DELEGATION_ID,
            link=link,
        )
    snap_err = snapshot_source_error(hooks.get("codex_snapshot"), src)
    if kind in {"gdoc", "drive", "google-doc"}:
        if snap_err and hooks.get(HOOK_MODIFIED.get(key, f"{key.replace('-', '_')}_modified")) is None:
            return _result(key, "ERROR", snap_err, link=link)
        hook_name = HOOK_MODIFIED.get(key, f"{key.replace('-', '_')}_modified")
        return check_drive_doc(
            key,
            src.get("id") or "",
            checkpoint,
            token=hooks.get("google_token"),
            urlopen_fn=hooks.get("urlopen_fn"),
            modified=hooks.get(hook_name),
            queue=queue,
            link=link,
        )
    if kind in {"sheet", "spreadsheet", "google-sheet"}:
        tabs = src.get("tabs") or []
        if isinstance(tabs, str):
            tabs = [part.strip() for part in re.split(r"[,|]", tabs) if part.strip()]
        tab_values = hooks.get("values_by_tab") or {}
        if snap_err and not any(tab_values.get(tab) for tab in tabs):
            return _result(key, "ERROR", snap_err, link=link)
        return check_sheet_tabs(
            key,
            src.get("id") or "",
            tabs,
            checkpoint,
            token=hooks.get("google_token"),
            urlopen_fn=hooks.get("urlopen_fn"),
            values_by_tab=hooks.get("values_by_tab"),
            queue=queue,
            link=link,
        )
    if kind in {"files", "mini-files", "file"}:
        return check_mini_files(
            checkpoint,
            home=hooks.get("home"),
            mtimes=hooks.get("mtimes"),
            paths=src.get("files"),
            key=key,
            link=link,
        )
    return _result(key, "ERROR", f"unknown source kind {kind}", link=link)



def _google_sync_row(queue: Path, when: dt.datetime) -> dict:
    """FAIL when Google writes are not actually landing, even if a tab's modifiedTime is fresh."""
    flag = Path(queue) / "ALERT-GSYNC.flag"
    try:
        import google_outbox as go
        st = go.load_state(queue)
        pending = go.pending(queue)
        mismatch = st.get("header_mismatch") or ""
        if mismatch:
            return _result("google-sync", "FAIL", f"header mismatch blocked writes: {mismatch}"[:240])
        # Nov 22 2026: the outbox batches one flush per 30 minutes, so 20+ fresh pending ops are normal
        # between flushes (27 pending, oldest 9 min, was reported as a Google sync FAIL and kept
        # DOCS-STALE raised). Judge by age: a write is stuck only when the oldest pending op has
        # outlived the flush interval plus grace, or a failed flush has not recovered within 15 min.
        oldest = None
        if pending:
            oldest = min(float(r.get("queued_at") or 0) for r in pending)
        oldest_min = int((when.timestamp() - oldest) / 60) if oldest else 0
        stuck_min = int(getattr(go, "MIN_INTERVAL_SEC", 1800) / 60) + 15
        stuck = bool(pending) and (oldest_min >= stuck_min or (st.get("last_flush_error") and oldest_min >= 15))
        if flag.is_file() or stuck:
            age = f", oldest {oldest_min} min" if oldest else ""
            return _result(
                "google-sync",
                "FAIL",
                f"{len(pending)} pending Google writes not confirmed by cell read-back{age}"[:240],
            )
        return _result("google-sync", "PASS", f"outbox pending={len(pending)}")
    except Exception as exc:
        if flag.is_file():
            return _result("google-sync", "FAIL", "ALERT-GSYNC is raised; write path is not healthy")
        raise


def check_all(queue: Path | None = None, now: dt.datetime | None = None, hooks: dict | None = None,
              checkpoint: dt.datetime | None = None, stale_demo: str | None = None) -> dict:
    """Return {checkpoint, rows, stale, ok} for the living docs.

    If queue/docs/SOURCES.tsv exists, that file is the source list. Otherwise the
    built-in 8 living docs (7 Google sources plus mini-files) are used. A source that cannot be authenticated or read
    is ERROR, never PASS. stale_demo re-checks one successfully read key against a
    later checkpoint without editing the real doc.
    """
    hooks = hooks or {}
    when = now_et(now)
    used_checkpoint = checkpoint if checkpoint is not None else last_checkpoint(when)
    q = hooks.get("queue", queue)
    rows: list[dict]
    sources_origin = "builtin"
    try:
        sources, sources_origin = load_sources(q, hooks=hooks, home=hooks.get("home"))
        hooks = ensure_google_reads(hooks, sources, q)
        rows = [check_source(src, used_checkpoint, hooks, q) for src in sources]
    except Exception as exc:
        sources = []
        rows = [_result("sources", "ERROR", f"source list failed: {exc}"[:240])]
    demo_checkpoint = None
    if stale_demo:
        demo_checkpoint = when + dt.timedelta(seconds=1)
        found = False
        demo_rows = []
        for row, src in zip(rows, sources or [None] * len(rows)):
            if row.get("key") != stale_demo:
                demo_rows.append(row)
                continue
            found = True
            if row.get("status") == "ERROR":
                detail = (row.get("detail") or "") + " (stale-demo skipped: source inaccessible)"
                demo_rows.append(_result(row["key"], "ERROR", detail, link=row.get("link")))
            elif src is None:
                demo_rows.append(_result(stale_demo, "ERROR", "stale-demo missing source row"))
            else:
                demo_rows.append(check_source(src, demo_checkpoint, hooks, q))
        if not found:
            demo_rows.append(_result(stale_demo, "ERROR", "stale-demo key not in source list"))
        rows = demo_rows
    # A Task Board modifiedTime PASS must not hide a write-path failure
    # (header mismatch or pending outbox). Check the Mini outbox flag too.
    # Skip this extra row when the source list itself failed or is empty so
    # those errors stay the only results.
    living = [r for r in rows if r.get("key") != "sources"]
    if q and living:
        try:
            rows.append(_google_sync_row(Path(q), when))
        except Exception as exc:
            rows.append(_result("google-sync", "ERROR", f"google-sync check failed: {type(exc).__name__}: {exc}"[:240]))
    stale = any(row["status"] != "PASS" for row in rows)
    return {
        "generated": when.strftime("%Y-%m-%d %H:%M ET"),
        "checkpoint": used_checkpoint.strftime("%Y-%m-%d %H:%M ET"),
        "sources": sources_origin,
        "google_auth": hooks.get("google_auth") or "",
        "codex_model": ((hooks.get("codex_snapshot") or {}).get("model") if isinstance(hooks.get("codex_snapshot"), dict) else "") or hooks.get("codex_model") or "",
        "stale_demo": stale_demo or "",
        "stale_demo_checkpoint": demo_checkpoint.strftime("%Y-%m-%d %H:%M ET") if demo_checkpoint else "",
        "rows": rows,
        "stale": stale,
        "ok": not stale,
        "pass_count": sum(1 for row in rows if row["status"] == "PASS"),
        "stale_count": sum(1 for row in rows if row["status"] == "STALE"),
        "error_count": sum(1 for row in rows if row["status"] == "ERROR"),
    }



def format_report(result: dict) -> str:
    lines = [
        f"Docs freshness vs checkpoint {result.get('checkpoint')} (generated {result.get('generated')})"
    ]
    origin = result.get("sources") or ""
    if origin:
        lines.append(f"sources: {origin}")
    if result.get("google_auth"):
        auth_line = f"google_auth: {result.get('google_auth')}"
        if result.get("codex_model") and result.get("google_auth") == "codex-plugin":
            auth_line += f" model={result.get('codex_model')}"
        lines.append(auth_line)
    if result.get("stale_demo"):
        lines.append(
            f"stale-demo: {result.get('stale_demo')} vs {result.get('stale_demo_checkpoint')}"
        )
    for row in result.get("rows") or []:
        lines.append(
            f"{row.get('status', 'ERROR')} {row.get('key') or row.get('name')}: {row.get('detail')} {row.get('link', '')}".rstrip()
        )
    if result.get("stale"):
        lines.append(
            f"STALE docs: {result.get('stale_count', 0)} stale, {result.get('error_count', 0)} error, "
            f"{result.get('pass_count', 0)} pass"
        )
    else:
        lines.append(f"PASS all {result.get('pass_count', 0)} living docs")
    return "\n".join(lines) + "\n"


def proof_rows(result: dict) -> list[list[str]]:
    rows = [["checkpoint", "generated_et", "doc", "status", "detail", "link"]]
    checkpoint = result.get("checkpoint") or ""
    generated = result.get("generated") or ""
    for row in result.get("rows") or []:
        rows.append([
            checkpoint,
            generated,
            row.get("key") or row.get("name") or "",
            row.get("status") or "",
            row.get("detail") or "",
            row.get("link") or "",
        ])
    return rows


def maybe_alert(queue: Path, result: dict, dry_run: bool = False, alert_fn=None, now=None) -> dict | None:
    if not result.get("stale"):
        return None
    stale_names = [
        f"{row.get('key')}={row.get('status')}"
        for row in result.get("rows") or []
        if row.get("status") != "PASS"
    ]
    reason = (
        f"Docs freshness STALE vs {result.get('checkpoint')}: "
        + ", ".join(stale_names)
        + ". Update the skipped docs, then rerun tools/docs_freshness.py. "
        "Overnight texts stay quiet except MORNING-PROOF; this flag is included in the 4:50 AM proof."
    )
    if alert_fn is not None:
        return alert_fn(Path(queue), "DOCS-STALE", reason, dry_run=dry_run, now=now)
    try:
        import raise_alert
        return raise_alert.raise_alert(Path(queue), "DOCS-STALE", reason, now=now, dry_run=dry_run)
    except Exception as exc:
        return {"wrote": False, "error": str(exc), "reason": reason}


def write_proof_sheet(result: dict, token: str | None = None, urlopen_fn=None,
                      sheet_id: str = PROOF_SHEET, queue: Path | None = None) -> str:
    tok = token if token is not None else google_token(queue)
    if not tok:
        return ""
    values = proof_rows(result)
    # Overwrite the Docs tab starting at A1 so the 4:50 AM run replaces the previous day.
    encoded = urllib.request.quote("Docs!A1:F50", safe="")
    url = (
        f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/{encoded}"
        "?valueInputOption=RAW"
    )
    body = json.dumps({"range": "Docs!A1:F50", "majorDimension": "ROWS", "values": values}).encode("utf-8")
    # PUT via Request method
    opener = urlopen_fn or urllib.request.urlopen
    headers = {
        "Authorization": f"Bearer {tok}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    request = urllib.request.Request(url, data=body, headers=headers, method="PUT")
    try:
        with opener(request, timeout=30) as response:
            payload = json.load(response)
    except Exception as exc:
        raise RuntimeError(f"proof Docs tab write failed: {exc}") from None
    return payload.get("updatedRange") or "Docs!A1"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--alert-if-stale", action="store_true")
    ap.add_argument("--write-proof-sheet", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--checkpoint",
        help="ET timestamp YYYY-MM-DD HH:MM that overrides the 8:30 PM / 5:00 AM checkpoint",
    )
    ap.add_argument(
        "--stale-demo",
        metavar="KEY",
        help="After a successful read, compare this key against a later checkpoint without editing the doc",
    )
    args = ap.parse_args(argv)
    checkpoint = parse_checkpoint_arg(args.checkpoint) if args.checkpoint else None
    result = check_all(Path(args.queue), checkpoint=checkpoint, stale_demo=args.stale_demo)
    sys.stdout.write(format_report(result))
    if args.alert_if_stale and not args.dry_run:
        if result.get("stale"):
            maybe_alert(Path(args.queue), result, dry_run=args.dry_run)
        else:
            try:
                import raise_alert
                raise_alert.clear_alert(Path(args.queue), "DOCS-STALE", dry_run=args.dry_run)
            except Exception:
                pass
    if args.write_proof_sheet and not args.dry_run:
        try:
            updated = write_proof_sheet(result, queue=Path(args.queue))
            if updated:
                print(f"proof Docs tab: {updated}")
            else:
                # COS audit Nov 20 2026: queue the write for the signed-in Codex Google path
                # instead of a silent skip (tools/google_outbox.py, ALERT-GSYNC if it stalls).
                try:
                    import google_outbox
                    google_outbox.enqueue(Path(args.queue), {
                        "kind": "sheet_values", "spreadsheet_id": PROOF_SHEET, "range": "Docs!A1",
                        "values": proof_rows(result), "key": "proof-sheet:Docs", "source": "docs_freshness"})
                    print("proof Docs tab: queued in google outbox (no direct token)")
                except Exception as exc:
                    print(f"proof Docs tab: ERROR queueing outbox write: {exc}")
                    return 1
        except Exception as exc:
            print(f"proof Docs tab: ERROR {exc}")
            return 1
    return 1 if result.get("stale") else 0


if __name__ == "__main__":
    raise SystemExit(main())
