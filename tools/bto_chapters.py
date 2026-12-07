#!/usr/bin/env python3
"""Turn a timed transcript into YouTube chapter lines for Beat The Odds.

YouTube rules enforced:
  * first chapter is 0:00
  * at least 3 chapters
  * each chapter is at least 10 seconds
  * times are strictly ascending
  * each line is `MM:SS Title` or `H:MM:SS Title`
  * titles are short and plain, with no em or en dashes

Every non-zero chapter start is snapped to a real transcript timestamp.
The tool never invents times. If the transcript is too short or untimed,
it exits non-zero and prints nothing to mix into a description.
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable

# YouTube requires a 0:00 start, 3+ chapters, and 10s minimum length.
MIN_CHAPTERS = 3
MIN_CHAPTER_SECS = 10
# Prefer longer chapters on a 60-90 minute podcast.
PREFERRED_MIN_SECS = 120
# Fill an unlabeled gap only when it is long enough to be its own topic.
MIN_GAP_TO_FILL = 480
MAX_TITLE_LEN = 42

EM_DASH = "\u2014"
EN_DASH = "\u2013"

STOP = {
    "a", "an", "the", "and", "or", "but", "if", "to", "of", "in", "on", "for",
    "with", "at", "by", "from", "as", "is", "was", "were", "be", "been", "being",
    "it", "this", "that", "those", "these", "they", "them", "their", "you", "your",
    "we", "us", "our", "i", "me", "my", "he", "she", "his", "her", "not", "no",
    "yes", "so", "just", "like", "really", "yeah", "uh", "um", "oh", "well",
    "then", "than", "there", "here", "what", "when", "where", "who", "how",
    "why", "which", "because", "about", "into", "over", "after", "before", "out",
    "up", "down", "got", "get", "getting", "go", "going", "gone", "went", "come",
    "coming", "came", "said", "say", "saying", "gonna", "wanna", "bro", "man",
    "guys", "kind", "sort", "thing", "things", "something", "anything",
    "everything", "nothing", "still", "also", "even", "only", "more", "most",
    "much", "many", "very", "too", "can", "could", "should", "would", "will",
    "don't", "didn't", "doesn't", "isn't", "aren't", "wasn't", "weren't",
    "can't", "won't", "it's", "i'm", "you're", "we're", "they're", "that's",
    "there's", "here's", "okay", "ok", "right", "yep", "nah", "yo", "wait",
    "know", "think", "thought", "gonna", "gotta", "lot", "little", "big",
    "good", "bad", "see", "seen", "look", "looking", "make", "made", "want",
    "need", "let", "lets", "let's", "back", "now", "one", "two", "three",
    "first", "last", "next", "new", "old", "people", "time", "times", "way",
    "gonna", "yeah", "all", "some", "any", "had", "has", "have", "having",
    "do", "did", "does", "doing", "done", "been", "being",
    "are", "am",
}

# Weak title words that should not be required anchors.
WEAK_TOPIC_WORDS = STOP | {
    "question", "questions", "talk", "behind", "our", "backs", "shift",
    "after", "threat", "will", "dispute", "lessons", "through", "much",
    "more", "odds", "beat", "episode", "podcast",
}

TRANSITION_RE = re.compile(
    r"\b("
    r"jump straight into|"
    r"let'?s (?:also )?(?:talk|get|move|go|start|jump)(?:\s+\w+){0,3}\s+(?:about|into|to|with)|"
    r"where do we want to start with|"
    r"moving on|"
    r"switching gears|"
    r"turn(?:s|ed|ing)? to|"
    r"next up|"
    r"i want to change topics|"
    r"i want to bring up|"
    r"before we (?:head off|go|wrap|close)|"
    r"did y'?all (?:hear|see|catch)"
    r")\b",
    re.IGNORECASE,
)

TOPIC_CUE_RE = re.compile(
    r"(?:change topics|bring up|did y'?all (?:hear|see|catch)|jump straight into|"
    r"talk about|start with|turn to)\W+(?P<rest>.+)",
    re.IGNORECASE,
)

CUE_TIME_RE = re.compile(
    r"^(\d{2}:\d{2}:\d{2}\.\d{3})\s-->\s(\d{2}:\d{2}:\d{2}\.\d{3})"
)
TIME_TAG_RE = re.compile(r"<(\d{2}:\d{2}:\d{2}\.\d{3})>")
TAG_RE = re.compile(r"</?c>")
LINE_TIME_RE = re.compile(
    r"^\[?(?P<h>\d{1,2}:)?(?P<m>\d{1,2}):(?P<s>\d{2}(?:\.\d+)?)\]?\s+(?P<text>.+)$"
)
CHAPTER_LINE_RE = re.compile(r"^(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\s+(\S.*)$")


class TranscriptError(Exception):
    """The input cannot produce honest chapter times."""


# --- time helpers ----------------------------------------------------------

def parse_clock(value: str) -> float:
    parts = value.strip().split(":")
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + float(s)
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + float(s)
    raise ValueError(f"not a clock time: {value!r}")


def format_ts(sec: float) -> str:
    sec_i = int(round(sec))
    if sec_i < 0:
        sec_i = 0
    h, rem = divmod(sec_i, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def tokenize(word: str) -> str:
    return re.sub(r"[^A-Za-z0-9']+", "", word).lower()


def strip_dashes(text: str) -> str:
    return text.replace(EM_DASH, " ").replace(EN_DASH, " ").replace(" - ", " ")


def clean_title(text: str) -> str:
    text = strip_dashes(text)
    text = re.sub(r"^>>\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip(" .,;:!?&")
    if len(text) > MAX_TITLE_LEN:
        cut = text[:MAX_TITLE_LEN].rsplit(" ", 1)[0]
        text = cut or text[:MAX_TITLE_LEN]
    if text and text[0].islower():
        text = text[0].upper() + text[1:]
    return text


# --- transcript loaders ----------------------------------------------------

def _collapse_phrase_repeats(words: list[tuple[float, str]]) -> list[tuple[float, str]]:
    toks = [w for _, w in words]
    times = [t for t, _ in words]
    out_t: list[float] = []
    out_w: list[str] = []
    i = 0
    while i < len(toks):
        collapsed = False
        for n in range(5, 1, -1):
            if i + 2 * n <= len(toks) and toks[i : i + n] == toks[i + n : i + 2 * n]:
                for k in range(n):
                    out_t.append(times[i + k])
                    out_w.append(toks[i + k])
                i += 2 * n
                collapsed = True
                break
        if not collapsed:
            out_t.append(times[i])
            out_w.append(toks[i])
            i += 1
    return list(zip(out_t, out_w))


def _clean_word(raw: str) -> str:
    w = (raw or "").replace("\xa0", " ").replace("&nbsp;", " ")
    w = w.replace("&gt;", ">").replace("&lt;", "<").replace("&amp;", "&")
    w = re.sub(r"\[(?:\s|&nbsp;|_)+\]", "", w)
    w = w.strip().lstrip(">").strip()
    if w.startswith("[") and w.endswith("]"):
        return ""
    return w


def load_json3(path: Path) -> list[tuple[float, str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    words: list[tuple[float, str]] = []
    for ev in data.get("events") or []:
        segs = ev.get("segs") or []
        start_ms = ev.get("tStartMs") or 0
        for seg in segs:
            tok = seg.get("utf8") or ""
            if tok == "\n" or not tok.strip():
                continue
            t = (start_ms + (seg.get("tOffsetMs") or 0)) / 1000.0
            w = _clean_word(tok)
            if w:
                words.append((t, w))
    return _collapse_phrase_repeats(words)


def load_srv3(path: Path) -> list[tuple[float, str]]:
    tree = ET.parse(path)
    words: list[tuple[float, str]] = []
    for p in tree.iter("p"):
        start_ms = int(p.get("t") or 0)
        segs = list(p.iter("s"))
        if segs:
            for s in segs:
                t = (start_ms + int(s.get("t") or 0)) / 1000.0
                w = _clean_word("".join(s.itertext()))
                if w:
                    words.append((t, w))
        else:
            w = _clean_word("".join(p.itertext()))
            if w:
                words.append((start_ms / 1000.0, w))
    return _collapse_phrase_repeats(words)


def load_vtt(path: Path) -> list[tuple[float, str]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    words: list[tuple[float, str]] = []
    for block in re.split(r"\n\s*\n", text):
        lines = [ln.rstrip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        match = None
        body: list[str] = []
        for ln in lines:
            if ln.startswith("WEBVTT") or ln.startswith("Kind:") or ln.startswith("Language:"):
                continue
            if ln.startswith("NOTE") or ln.isdigit():
                continue
            if match is None:
                match = CUE_TIME_RE.match(ln)
                if match:
                    continue
            body.append(ln)
        if not match or not body:
            continue
        start = parse_clock(match.group(1))
        last = body[-1]
        if TIME_TAG_RE.search(last) or "<c>" in last:
            pieces = re.split(r"(<\d{2}:\d{2}:\d{2}\.\d{3}>)", last)
            leading = _clean_word(TAG_RE.sub("", pieces[0]))
            # Leading untagged text is often the previous caption line. Skip it.
            i = 1
            while i < len(pieces) - 1:
                if TIME_TAG_RE.match(pieces[i]):
                    t = parse_clock(pieces[i][1:-1])
                    w = _clean_word(TAG_RE.sub("", pieces[i + 1]))
                    if w:
                        for tok in w.split():
                            words.append((t, tok))
                    i += 2
                else:
                    i += 1
            # If the last line started with a new untagged word (no previous line
            # above it), keep that word at the cue start.
            if leading and len(body) == 1:
                for tok in leading.split():
                    words.append((start, tok))
        else:
            # Manual VTT: take the last non-empty caption line, skip exact repeats later.
            clean = _clean_word(TAG_RE.sub("", last))
            clean = TIME_TAG_RE.sub("", clean).strip()
            if clean:
                for tok in clean.split():
                    words.append((start, tok))
    return _collapse_phrase_repeats(words)


def load_whisper_json(path: Path) -> list[tuple[float, str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    words: list[tuple[float, str]] = []
    if isinstance(data, dict) and data.get("words"):
        for item in data["words"]:
            w = _clean_word(str(item.get("word") or item.get("text") or ""))
            if w:
                words.append((float(item.get("start") or 0), w))
        return _collapse_phrase_repeats(words)
    segments = []
    if isinstance(data, dict):
        segments = data.get("segments") or data.get("transcription") or []
    elif isinstance(data, list):
        segments = data
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        if seg.get("words"):
            for item in seg["words"]:
                w = _clean_word(str(item.get("word") or item.get("text") or ""))
                if w:
                    words.append((float(item.get("start") or seg.get("start") or 0), w))
            continue
        text = _clean_word(str(seg.get("text") or ""))
        start = float(seg.get("start") or 0)
        if text:
            for tok in text.split():
                words.append((start, tok))
    if not words:
        raise TranscriptError(f"no timed words in {path}")
    return _collapse_phrase_repeats(words)


def load_timed_text(path: Path) -> list[tuple[float, str]]:
    words: list[tuple[float, str]] = []
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = LINE_TIME_RE.match(ln.strip())
        if not m:
            continue
        h = m.group("h")
        clock = (h or "") + f"{m.group('m')}:{m.group('s')}"
        t = parse_clock(clock)
        text = _clean_word(m.group("text"))
        if text:
            for tok in text.split():
                words.append((t, tok))
    if not words:
        raise TranscriptError(f"no timed lines in {path}")
    return _collapse_phrase_repeats(words)


def load_transcript(path: Path) -> list[tuple[float, str]]:
    suffix = path.suffix.lower()
    name = path.name.lower()
    if suffix == ".json3" or name.endswith(".json3"):
        return load_json3(path)
    if suffix == ".srv3" or name.endswith(".srv3"):
        return load_srv3(path)
    if suffix == ".vtt":
        return load_vtt(path)
    if suffix in {".json"}:
        # Whisper vs youtube json3 saved as .json
        raw = path.read_text(encoding="utf-8", errors="replace")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise TranscriptError(f"invalid JSON: {path}") from exc
        if isinstance(data, dict) and data.get("wireMagic") == "pb3":
            return load_json3(path)
        return load_whisper_json(path)
    if suffix in {".txt", ".srt", ".md"}:
        return load_timed_text(path)
    # Try JSON then VTT then timed text.
    try:
        return load_json3(path)
    except Exception:
        pass
    try:
        return load_vtt(path)
    except Exception:
        pass
    return load_timed_text(path)


# --- topic anchors ---------------------------------------------------------

def split_title_topics(title: str) -> list[str]:
    if not title:
        return []
    t = strip_dashes(title)
    parts = re.split(r"\s*(?:&|,)\s*", t)
    out = []
    for part in parts:
        part = re.sub(r"\s+", " ", part).strip(" .")
        if not part:
            continue
        if part.lower() in {"beat the odds", "bto"}:
            continue
        out.append(part)
    return out


def topic_keywords(topic: str) -> list[str]:
    words = [tokenize(w) for w in re.findall(r"[A-Za-z0-9']+", topic)]
    kws = [w for w in words if w and w not in STOP and len(w) > 2]
    extras = {
        "ipo": ["ipo", "s1"],
        "nvidia": ["nvidia", "jensen"],
        "jensen": ["jensen", "nvidia"],
        "cybersecurity": ["cybersecurity", "cyber", "outage", "outages"],
        "infrastructure": ["infrastructure", "outage", "outages"],
        "agents": ["agents", "agent"],
        "midterm": ["midterm", "midterms", "election", "elections"],
        "centers": ["datacenter", "datacenters"],
        "center": ["datacenter", "datacenters"],
    }
    out: list[str] = []
    seen = set()
    for w in kws:
        for item in [w] + extras.get(w, []):
            if item not in seen:
                seen.add(item)
                out.append(item)
    return out


def _stem(word: str) -> str:
    for suf in ("ing", "ers", "ies", "es", "s"):
        if word.endswith(suf) and len(word) - len(suf) >= 4:
            if suf == "ies":
                return word[:-3] + "y"
            return word[: -len(suf)]
    return word


def rare_anchors(keywords: Iterable[str], words: list[tuple[float, str]]) -> list[str]:
    counts: dict[str, int] = collections.Counter(tokenize(w) for _, w in words)
    present = [k for k in keywords if counts.get(k, 0) > 0 and k not in WEAK_TOPIC_WORDS]
    if not present:
        return []
    # Prefer the rarer keywords actually spoken. If a topic has a clearly
    # rare term (ipo, outage), do not let a common name fire too early.
    present_sorted = sorted(present, key=lambda k: (counts[k], len(k)))
    rarest_count = counts[present_sorted[0]]
    anchors = [k for k in present_sorted if counts[k] <= max(rarest_count * 3, rarest_count + 2)]
    cutoff = max(1, math.ceil(len(present) / 2))
    anchors = anchors[: max(cutoff, len(anchors) if len(anchors) <= 2 else cutoff)]
    # Keep morphological variants (agent/agents) so a rare singular does not
    # drop the plural that actually marks the discussion.
    stems = {_stem(a) for a in anchors}
    for k in present:
        if k not in anchors and _stem(k) in stems:
            anchors.append(k)
    return anchors


def snap_time(words: list[tuple[float, str]], t: float) -> float:
    if t <= 0:
        return 0.0
    times = [w[0] for w in words]
    # Prefer the first word at or after t, else the nearest earlier word.
    later = [x for x in times if x >= t - 0.05]
    if later:
        return later[0]
    return times[-1] if times else 0.0


def _window_score(hits: list[tuple[float, str]], t: float, window: float) -> int:
    return sum(1 for ht, _ in hits if t <= ht < t + window)


def cluster_onset(
    words: list[tuple[float, str]],
    anchors: list[str],
    window: float = 180.0,
    min_hits: int = 2,
    min_region_hits: int = 3,
    family: list[str] | None = None,
) -> float | None:
    """Return the start of the strongest sustained cluster for these anchors."""
    anchors_set = set(anchors)
    hits = [(t, w) for t, w in words if tokenize(w) in anchors_set]
    if not hits:
        return None
    # Very rare terms (IPO said twice, 40 minutes apart): pick the mention
    # with the most related family words around it, not the first aside.
    if 1 <= len(hits) <= 3:
        family_set = set(family or anchors)
        best_t = None
        best_s = -1
        for ht, _ in hits:
            nearby = [tokenize(w) for tt, w in words if ht - 30 <= tt <= ht + 180]
            score = sum(1 for tok in nearby if tok in family_set)
            if score > best_s:
                best_s = score
                best_t = ht
        if best_t is not None and best_s >= 2:
            return snap_time(words, best_t)
        if len(hits) < min_hits:
            return None

    if len(hits) < min_hits:
        return None

    start = hits[0][0]
    end = hits[-1][0]
    best_score = 0
    best_t = None
    t = max(0.0, start - 15)
    scores: list[tuple[float, int]] = []
    while t <= end:
        score = _window_score(hits, t, window)
        scores.append((t, score))
        if score > best_score:
            best_score = score
            best_t = t
        t += 15
    if best_t is None or best_score < min_hits:
        return None

    # Walk backward from the peak so we open at the start of the discussion,
    # not the densest later minute.
    floor = max(min_hits, int(best_score * 0.35) or min_hits)
    onset_window = best_t
    for wt, score in reversed(scores):
        if wt > best_t:
            continue
        if score >= floor:
            onset_window = wt
        else:
            # Allow a short dip, but stop on a real gap.
            if best_t - wt > window:
                break
    region_hits = [ht for ht, _ in hits if onset_window - 15 <= ht < onset_window + window]
    if not region_hits:
        region_hits = [ht for ht, _ in hits if best_t - 30 <= ht < best_t + window + 30]
    if len(region_hits) < min_region_hits and best_score < 4:
        if not (len(region_hits) >= 2 and region_hits[-1] - region_hits[0] <= 240):
            return None
    return snap_time(words, region_hits[0])


def topic_transition_onset(
    words: list[tuple[float, str]],
    anchors: list[str],
    trans: list[float],
) -> float | None:
    """Use a spoken transition only when the topic is named and then discussed."""
    anchors_set = set(anchors)
    for tr in trans:
        nearby = [tokenize(w) for t, w in words if tr - 5 <= t <= tr + 50]
        if not (set(nearby) & anchors_set):
            continue
        after = sum(1 for t, w in words if tr <= t < tr + 360 and tokenize(w) in anchors_set)
        if after >= 2:
            return snap_time(words, tr)
    return None


def transition_times(words: list[tuple[float, str]]) -> list[float]:
    """Return the actual spoken time of each transition phrase."""
    if not words:
        return []
    text = " ".join(w for _, w in words)
    char_to_word: list[int] = []
    for i, (_, w) in enumerate(words):
        if i:
            char_to_word.append(i)  # space belongs to the following word
        char_to_word.extend([i] * len(w))
    times: list[float] = []
    for m in TRANSITION_RE.finditer(text):
        idx = min(m.start(), len(char_to_word) - 1)
        t = words[char_to_word[idx]][0]
        if not times or t - times[-1] >= 20:
            times.append(t)
    return times


def nearest_transition(trans: list[float], t: float, radius: float = 90.0) -> float | None:
    if not trans or t is None:
        return None
    best = None
    best_d = radius + 1
    for tr in trans:
        d = abs(tr - t)
        if d < best_d:
            best = tr
            best_d = d
    return best if best_d <= radius else None


# --- tiling and titles -----------------------------------------------------

def word_blocks(words: list[tuple[float, str]], block_secs: float = 120.0):
    if not words:
        return []
    blocks = []
    t = words[0][0]
    end = words[-1][0]
    i = 0
    while t <= end and i < len(words):
        te = t + block_secs
        bag: collections.Counter[str] = collections.Counter()
        text: list[str] = []
        first_t = None
        while i < len(words) and words[i][0] < te:
            if first_t is None:
                first_t = words[i][0]
            tok = tokenize(words[i][1])
            if tok and tok not in STOP and len(tok) > 2:
                bag[tok] += 1
            text.append(words[i][1])
            i += 1
        blocks.append((first_t if first_t is not None else t, te, bag, " ".join(text)))
        t = te
    return blocks


def jaccard(a: collections.Counter, b: collections.Counter) -> float:
    if not a or not b:
        return 0.0
    sa, sb = set(a), set(b)
    union = len(sa | sb)
    return len(sa & sb) / union if union else 0.0


def tile_cut_times(words: list[tuple[float, str]]) -> list[float]:
    blocks = word_blocks(words, 120)
    if len(blocks) < 5:
        return []
    sims = [jaccard(blocks[i][2], blocks[i + 1][2]) for i in range(len(blocks) - 1)]
    depths = []
    for i, s in enumerate(sims):
        left = max(sims[max(0, i - 2) : i + 1])
        right = max(sims[i : min(len(sims), i + 3)])
        depths.append((left - s) + (right - s))
    mean = sum(depths) / len(depths)
    var = sum((d - mean) ** 2 for d in depths) / len(depths)
    std = math.sqrt(var)
    thresh = mean + 0.7 * std
    chosen: list[int] = []
    for i in sorted(range(len(depths)), key=lambda j: depths[j], reverse=True):
        if depths[i] < thresh:
            continue
        if any(abs(i - c) < 3 for c in chosen):
            continue
        chosen.append(i)
    chosen.sort()
    times = []
    for i in chosen:
        if i + 1 < len(blocks) and blocks[i + 1][0] is not None:
            times.append(snap_time(words, blocks[i + 1][0]))
    return times


def distinctive_terms(segment_words: list[tuple[float, str]], all_words: list[tuple[float, str]], k: int = 8) -> list[str]:
    seg = collections.Counter(
        tokenize(w) for _, w in segment_words if tokenize(w) and tokenize(w) not in STOP and len(tokenize(w)) > 2
    )
    allc = collections.Counter(
        tokenize(w) for _, w in all_words if tokenize(w) and tokenize(w) not in STOP and len(tokenize(w)) > 2
    )
    scored = []
    total = max(sum(allc.values()), 1)
    for term, c in seg.items():
        idf = math.log((total + 1) / (allc[term] + 0.5))
        scored.append((c * idf, term))
    scored.sort(reverse=True)
    return [t for _, t in scored[:k]]


FILLER_WORDS = STOP | {"um", "uh", "ah", "huh", "hmm", "like", "just", "y'all", "yal"}


def _content_ratio(title: str) -> float:
    parts = [tokenize(w) for w in title.split() if tokenize(w)]
    if not parts:
        return 0.0
    return sum(1 for p in parts if p not in STOP) / len(parts)


LEADING_ARTICLES = {"the", "a", "an"}
WEAK_TITLE_WORDS = {
    "quick", "real", "kind", "funny", "ideas", "stuff", "thing", "things",
    "anyway", "maybe", "probably", "believe", "forget", "gonna", "wanna",
}


def is_quality_title(title: str | None) -> bool:
    if not title:
        return False
    title = title.strip()
    if len(title) < 4:
        return False
    if EM_DASH in title or EN_DASH in title or " - " in title:
        return False
    parts = [tokenize(w) for w in title.split() if tokenize(w)]
    if not parts:
        return False
    content = [p for p in parts if p not in STOP and p not in LEADING_ARTICLES]
    if len(content) < 2:
        return False
    if _content_ratio(title) < 0.4:
        return False
    first = parts[0]
    if first in STOP and first not in LEADING_ARTICLES:
        return False
    if all(p in WEAK_TITLE_WORDS for p in content):
        return False
    if len(set(parts)) < len(parts) and len(parts) <= 4:
        if not any(w[0].isupper() for w in title.split() if w not in {"I"}):
            return False
    return True


def _phrase_from_cue(text: str) -> str | None:
    m = TOPIC_CUE_RE.search(text)
    if not m:
        return None
    rest = m.group("rest")
    rest = re.sub(r"I think.*$", "", rest)
    # Try each sentence so "real quick." is skipped in favor of the topic.
    pieces = re.split(r"(?<=[.!?])\s+|\s+>>\s+", rest)
    pieces = [rest] + pieces
    seen = set()
    for piece in pieces:
        if piece in seen:
            continue
        seen.add(piece)
        piece = re.sub(
            r"^(?:um+|uh+|ah+|like|just|so|and|about|the|one thing|real quick|,|\.)+\s*",
            "",
            piece,
            flags=re.I,
        )
        piece = re.sub(r"\b(?:did y'?all (?:hear|see|catch)(?: about)?|before we (?:head off|go))\b[\s,]*", "", piece, flags=re.I)
        tokens = []
        mid_skip = {"um", "uh", "ah", "like", "just"}
        for w in piece.split():
            lw = tokenize(w)
            if not lw:
                continue
            if lw in mid_skip:
                continue
            if lw == "the" and tokens and tokenize(tokens[-1]) == "the":
                continue
            tokens.append(w.strip(".,!?" + chr(34) + chr(39)))
            if len(tokens) >= 12:
                break
        while tokens and tokenize(tokens[-1]) in FILLER_WORDS:
            tokens.pop()
        # Prefer a short window starting at the first proper noun (Apple, Alzheimer).
        proper = [
            i
            for i, tok in enumerate(tokens)
            if tok[:1].isupper()
            and tokenize(tok) not in STOP
            and tokenize(tok) not in {"I", "Yeah", "So", "And", "But", "The", "Oh"}
        ]
        if proper:
            i = proper[0]
            window = tokens[i : i + 6]
            while window and tokenize(window[-1]) in FILLER_WORDS | {"to", "of", "in"}:
                window.pop()
            cand = clean_title(" ".join(window))
            if is_quality_title(cand):
                return cand
        cand = clean_title(" ".join(tokens[:8]))
        if is_quality_title(cand):
            return cand
    return None


def title_from_segment(
    segment_words: list[tuple[float, str]],
    all_words: list[tuple[float, str]],
    episode_topics: list[str],
) -> str | None:
    if not segment_words:
        return None
    text = " ".join(w for _, w in segment_words)
    bag = collections.Counter(tokenize(w) for _, w in segment_words)
    best_topic = None
    best_score = 0
    for topic in episode_topics:
        kws = topic_keywords(topic)
        anchors = rare_anchors(kws, all_words) or [k for k in kws if k not in WEAK_TOPIC_WORDS]
        score = sum(bag[k] for k in anchors)
        if score > best_score:
            best_score = score
            best_topic = topic
    if best_topic and best_score >= 3:
        return clean_title(best_topic)

    early_text = " ".join(
        w for t, w in segment_words if t <= segment_words[0][0] + 90
    ) or text
    cued = _phrase_from_cue(early_text)
    if cued:
        return cued

    terms = distinctive_terms(segment_words, all_words)
    if not terms:
        return None
    horizon = segment_words[0][0] + 180
    early = [w for t, w in segment_words if t <= horizon] or [w for _, w in segment_words[:80]]
    top_set = set(terms[:4])
    for i, w in enumerate(early):
        if tokenize(w) not in top_set:
            continue
        lo = i
        while lo < len(early) and tokenize(early[lo]) in STOP:
            lo += 1
        phrase = []
        for ww in early[lo : lo + 6]:
            token = ww.strip(".,!?\"'")
            if not token:
                continue
            phrase.append(token)
            if len(phrase) >= 3 and tokenize(token) not in STOP:
                if len(" ".join(phrase)) >= 12:
                    break
        cand = clean_title(" ".join(phrase))
        if is_quality_title(cand):
            return cand
    picked = []
    for t in terms:
        if t not in STOP and t not in picked:
            picked.append(t)
        if len(picked) == 3:
            break
    if not picked:
        return None
    cand = clean_title(" ".join(w.capitalize() for w in picked))
    return cand if is_quality_title(cand) else None


# --- chapter assembly ------------------------------------------------------

def segment_words_between(
    words: list[tuple[float, str]], start: float, end: float
) -> list[tuple[float, str]]:
    return [w for w in words if start <= w[0] < end]


def merge_short_chapters(
    chapters: list[tuple[float, str]],
    duration: float,
    min_secs: int = PREFERRED_MIN_SECS,
) -> list[tuple[float, str]]:
    if not chapters:
        return chapters
    # Merge forward any chapter that would be shorter than min_secs, keeping
    # the earlier title (except when the earlier title is Opening and the
    # next title is a real topic far enough in... we still merge if short).
    while True:
        if len(chapters) <= MIN_CHAPTERS:
            # Relax the minimum toward the YouTube floor so we can keep 3.
            if min_secs > MIN_CHAPTER_SECS:
                min_secs = MIN_CHAPTER_SECS
            else:
                break
        bounds = [c[0] for c in chapters] + [duration]
        too_short = None
        for i in range(len(chapters)):
            if bounds[i + 1] - bounds[i] < min_secs:
                too_short = i
                break
        if too_short is None:
            break
        i = too_short
        if i == 0 and len(chapters) > 1:
            # Drop the following start; keep 0:00 title unless it is Opening
            # and the next title is more specific.
            t0, title0 = chapters[0]
            _, title1 = chapters[1]
            keep = title1 if title0.lower() == "opening" else title0
            chapters = [(t0, keep)] + chapters[2:]
        else:
            # Drop this late short start; the previous chapter absorbs it.
            chapters = chapters[:i] + chapters[i + 1 :]
    return chapters


def assign_titles(
    starts: list[float],
    words: list[tuple[float, str]],
    duration: float,
    episode_topics: list[str],
    topic_onsets: dict[str, float],
) -> list[tuple[float, str]]:
    chapters: list[tuple[float, str]] = []
    used_topics = set()
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else duration
        # If a title topic onsets in this chapter, use that official label.
        title = None
        for topic, onset in topic_onsets.items():
            if topic in used_topics:
                continue
            if start - 5 <= onset < end - MIN_CHAPTER_SECS:
                title = clean_title(topic)
                used_topics.add(topic)
                break
        if title is None:
            if i == 0 and start == 0:
                title = "Opening"
            else:
                title = title_from_segment(
                    segment_words_between(words, start, end), words, episode_topics
                )
        if not title:
            title = "Opening" if i == 0 else None
        if not title:
            # Cannot label honestly; skip this cut and let the previous chapter run.
            continue
        if i > 0 and not is_quality_title(title):
            continue
        chapters.append((start, title))
    if chapters and chapters[0][0] != 0:
        chapters.insert(0, (0.0, "Opening"))
    if not chapters:
        chapters = [(0.0, "Opening")]
    # Deduplicate identical adjacent titles by merging.
    deduped: list[tuple[float, str]] = []
    for t, title in chapters:
        if deduped and deduped[-1][1].lower() == title.lower():
            continue
        deduped.append((t, title))
    return deduped


def chapters_from_words(
    words: list[tuple[float, str]],
    *,
    title: str | None = None,
    duration: float | None = None,
) -> list[tuple[float, str]]:
    if not words:
        raise TranscriptError("transcript has no timed words")
    last = words[-1][0]
    duration = float(duration) if duration else last
    if duration < last:
        duration = last
    if duration < (MIN_CHAPTERS * MIN_CHAPTER_SECS):
        raise TranscriptError("media is too short for YouTube chapters")

    episode_topics = split_title_topics(title or "")
    trans = transition_times(words)
    topic_onsets: dict[str, float] = {}
    starts = {0.0}

    for topic in episode_topics:
        kws = topic_keywords(topic)
        anchors = rare_anchors(kws, words)
        if not anchors:
            continue
        onset = topic_transition_onset(words, anchors, trans)
        if onset is None:
            onset = cluster_onset(words, anchors, family=kws)
        if onset is None:
            continue
        if onset < 15:
            # Keep a very early topic as the Opening label rather than a 10s intro.
            topic_onsets[topic] = onset
            continue
        topic_onsets[topic] = onset
        starts.add(onset)

    def _far(t: float) -> bool:
        return t >= 20 and t <= duration - MIN_CHAPTER_SECS and all(
            abs(t - s) >= MIN_GAP_TO_FILL for s in starts
        )

    def _labeled() -> int:
        return 1 + sum(1 for t in starts if t > 0)

    # Extra cuts are only added when official title topics do not already
    # give three chapters. Spoken topic changes come first; tiling is fallback.
    if _labeled() < MIN_CHAPTERS:
        for t in trans:
            if _far(t):
                starts.add(snap_time(words, t))
    if _labeled() < MIN_CHAPTERS:
        for t in tile_cut_times(words):
            if _far(t):
                starts.add(snap_time(words, t))

    ordered = sorted(starts)
    # Drop cuts too close together before titling.
    pruned = [ordered[0]]
    for t in ordered[1:]:
        if t - pruned[-1] >= PREFERRED_MIN_SECS:
            pruned.append(t)
    chapters = assign_titles(pruned, words, duration, episode_topics, topic_onsets)
    chapters = merge_short_chapters(chapters, duration, PREFERRED_MIN_SECS)
    chapters = merge_short_chapters(chapters, duration, MIN_CHAPTER_SECS)

    if len(chapters) < MIN_CHAPTERS:
        raise TranscriptError(
            f"only {len(chapters)} honest chapter(s) found; need at least {MIN_CHAPTERS}"
        )
    errors = validate_chapters(chapters, duration, words)
    if errors:
        raise TranscriptError("; ".join(errors))
    return chapters


def validate_chapters(
    chapters: list[tuple[float, str]],
    duration: float | None = None,
    words: list[tuple[float, str]] | None = None,
) -> list[str]:
    errors: list[str] = []
    if len(chapters) < MIN_CHAPTERS:
        errors.append(f"need at least {MIN_CHAPTERS} chapters, got {len(chapters)}")
    if not chapters or round(chapters[0][0]) != 0:
        errors.append("first chapter must start at 0:00")
    prev = -1
    cue_times = None
    if words:
        cue_times = {int(round(t)) for t, _ in words}
        cue_times.add(0)
    for i, (t, title) in enumerate(chapters):
        if t < 0:
            errors.append(f"negative time at chapter {i + 1}")
        if t <= prev:
            errors.append(f"times are not strictly ascending around {format_ts(t)}")
        prev = t
        if EM_DASH in title or EN_DASH in title or " - " in title:
            errors.append(f"title has a dash: {title!r}")
        if not title or title.strip() != title:
            errors.append(f"empty or padded title: {title!r}")
        if "\n" in title:
            errors.append("title contains a newline")
        line = f"{format_ts(t)} {title}"
        if not CHAPTER_LINE_RE.match(line):
            errors.append(f"bad chapter line: {line!r}")
        if i > 0 and words is not None and cue_times is not None:
            # After rounding to whole seconds the time must still match a cue.
            if int(round(t)) not in cue_times and not any(abs(t - w[0]) <= 0.51 for w in words):
                errors.append(f"invented timestamp {format_ts(t)}")
    ends = [c[0] for c in chapters] + ([duration] if duration is not None else [])
    if duration is not None:
        for i in range(len(chapters)):
            length = ends[i + 1] - ends[i]
            if length < MIN_CHAPTER_SECS:
                errors.append(
                    f"chapter {format_ts(chapters[i][0])} is only {length:.1f}s"
                )
    return errors


def format_chapters(chapters: list[tuple[float, str]]) -> str:
    return "\n".join(f"{format_ts(t)} {title}" for t, title in chapters)


TIMESTAMP_HEADER = "Timestamps:"


def merge_into_description(description: str, chapter_block: str) -> str:
    """Keep existing text and insert or replace a Timestamps section.

    Places the block just before a trailing Patreon line when one exists.
    Does not rewrite any other wording.
    """
    desc = description.replace("\r\n", "\n")
    if desc.endswith("\n"):
        desc = desc[:-1]
    block = chapter_block.strip()
    if not block.startswith(TIMESTAMP_HEADER):
        block = TIMESTAMP_HEADER + "\n" + block

    # Replace an existing Timestamps or Chapters section.
    existing = re.search(
        r"\n*(?:Timestamps|Chapters):[ \t]*\n(?:(?:\d{1,2}:)?\d{1,2}:\d{2}\s+\S.*\n?)+",
        desc,
    )
    if existing:
        start, end = existing.span()
        return desc[:start].rstrip() + "\n\n" + block + "\n" + desc[end:].lstrip("\n")

    patreon = re.search(r"\n(Support Beat The Odds on Patreon:.*)$", desc, re.IGNORECASE)
    if patreon:
        return desc[: patreon.start()].rstrip() + "\n\n" + block + "\n" + desc[patreon.start() :]
    if desc.strip():
        return desc.rstrip() + "\n\n" + block + "\n"
    return block + "\n"


def chapters_from_transcript(
    path: Path,
    *,
    title: str | None = None,
    duration: float | None = None,
) -> list[tuple[float, str]]:
    words = load_transcript(path)
    return chapters_from_words(words, title=title, duration=duration)


# --- CLI -------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    p.add_argument("--transcript", help="Timed transcript: json3, vtt, srv3, Whisper JSON, or MM:SS lines")
    p.add_argument("--title", default="", help="Episode title; used to label known topics")
    p.add_argument("--description", default="", help="Existing description file to merge into")
    p.add_argument("--duration", type=float, default=None, help="Episode length in seconds")
    p.add_argument("--out", default="", help="Write the merged description (or chapter block) here")
    p.add_argument("--chapters-out", default="", help="Write only the chapter lines here")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.transcript:
        build_parser().print_help()
        return 2
    path = Path(args.transcript)
    if not path.is_file():
        print(f"error: transcript not found: {path}", file=sys.stderr)
        return 2
    try:
        chapters = chapters_from_transcript(
            path, title=args.title or None, duration=args.duration
        )
    except TranscriptError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    block = format_chapters(chapters)
    if args.description:
        dpath = Path(args.description)
        existing = dpath.read_text(encoding="utf-8") if dpath.is_file() else args.description
        output = merge_into_description(existing, block)
    else:
        output = TIMESTAMP_HEADER + "\n" + block + "\n"
    if args.chapters_out:
        Path(args.chapters_out).write_text(block + "\n", encoding="utf-8")
    if args.out:
        Path(args.out).write_text(output, encoding="utf-8")
    sys.stdout.write(output if output.endswith("\n") else output + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
