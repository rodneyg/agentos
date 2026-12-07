#!/usr/bin/env python3
"""Render a media draft (t1512u media lane, docs/media-loop.md).

One spec JSON -> 9:16 (1080x1920) and 16:9 (1920x1080) MP4 drafts with burned-in captions, an SRT file,
and an optional narration track. Inputs are real screenshots/recordings/episode cuts listed in the spec.

    media/venv/bin/python tools/media_render.py SPEC.json [--formats vertical,landscape] [--dry-run]

Spec keys (paths relative to the spec file):
  id, bg (hex), title (optional top label, vertical only), audio (optional mp3), audio_offset (s),
  segments: [{"src": file, "dur": s} for stills | {"src": file, "start": s, "end": s} for video |
             {"card": ["line 1", "line 2"], "dur": s} for a text end card];
             optional "vcrop"/"crop": [x, y, w, h] source crop for the vertical/landscape cut],
  captions: [{"t0": s, "t1": s, "text": "..."}]
Nothing here posts, uploads or spends credits. Pillow is only needed for a real render (not for --dry-run).
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FORMATS = {
    # name: canvas W, H, content box (x, y, w, h), caption box centre y, caption font size, wrap width px
    "vertical": {"W": 1080, "H": 1920, "box": (40, 360, 1000, 1120), "cap_y": 1640, "font": 58, "wrap": 960,
                 "title_y": 230, "title_font": 64},
    "landscape": {"W": 1920, "H": 1080, "box": (60, 30, 1800, 830), "cap_y": 965, "font": 48, "wrap": 1700,
                  "title_y": None, "title_font": 0},
}
FONT_CANDIDATES = ["/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
FPS = 30
BANNED = ("\u2014", "\u2013")  # no em or en dashes in burned captions


def load_spec(path: Path) -> dict:
    spec = json.loads(path.read_text(encoding="utf-8"))
    base = path.resolve().parent
    spec["_base"] = str(base)
    problems = validate(spec)
    if problems:
        raise SystemExit("spec invalid: " + "; ".join(problems))
    return spec


def validate(spec: dict) -> list:
    out = []
    if not spec.get("id"):
        out.append("id required")
    segs = spec.get("segments") or []
    if not segs:
        out.append("segments required")
    for i, s in enumerate(segs):
        if "card" in s:
            if not s.get("dur"):
                out.append(f"segment {i}: card needs dur")
        elif not s.get("src"):
            out.append(f"segment {i}: src required")
        elif "dur" not in s and not ("start" in s and "end" in s):
            out.append(f"segment {i}: needs dur (still) or start/end (video)")
    for c in spec.get("captions") or []:
        if any(b in str(c.get("text", "")) for b in BANNED):
            out.append(f"caption has an em or en dash: {c.get('text')!r}")
        if float(c.get("t1", 0)) <= float(c.get("t0", 0)):
            out.append(f"caption t1 <= t0: {c.get('text')!r}")
    if any(b in str(spec.get("title", "")) for b in BANNED):
        out.append("title has an em or en dash")
    return out


def seg_duration(s: dict) -> float:
    return float(s["dur"]) if "dur" in s else float(s["end"]) - float(s["start"])


def total_duration(spec: dict) -> float:
    return round(sum(seg_duration(s) for s in spec["segments"]), 3)


def _hex(c: str) -> str:
    return "0x" + c.lstrip("#")


def segment_cmd(spec: dict, s: dict, src: Path, fmt: str, out: Path) -> list:
    f = FORMATS[fmt]
    x, y, w, h = f["box"]
    crop = s.get("vcrop") if fmt == "vertical" else s.get("crop")
    pre = f"crop={crop[2]}:{crop[3]}:{crop[0]}:{crop[1]}," if crop else ""
    vf = (f"{pre}scale=w={w}:h={h}:force_original_aspect_ratio=decrease,"
          f"pad={f['W']}:{f['H']}:{x}+({w}-iw)/2:{y}+({h}-ih)/2:color={_hex(spec.get('bg', '#F5F3EE'))},"
          f"fps={FPS},format=yuv420p,setsar=1")
    if "start" in s:
        inp = ["-ss", str(s["start"]), "-to", str(s["end"]), "-i", str(src)]
    else:
        inp = ["-loop", "1", "-t", str(s["dur"]), "-i", str(src)]
    return ["ffmpeg", "-v", "error", "-y", *inp, "-an", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "20", "-t", str(seg_duration(s)), str(out)]


def srt(captions: list) -> str:
    def ts(t):
        ms = int(round(float(t) * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "".join(f"{i}\n{ts(c['t0'])} --> {ts(c['t1'])}\n{c['text']}\n\n" for i, c in enumerate(captions, 1))


def plan(spec: dict, fmt: str, work: Path, out_dir: Path) -> dict:
    base = Path(spec["_base"])
    steps = []
    clips = []
    for i, s in enumerate(spec["segments"]):
        clip = work / f"{fmt}-seg{i:02d}.mp4"
        src = work / f"card{i:02d}-{fmt}.png" if "card" in s else base / s["src"]
        steps.append(segment_cmd(spec, s, src, fmt, clip))
        clips.append(clip)
    return {"format": fmt, "steps": steps, "clips": clips, "duration": total_duration(spec),
            "out": out_dir / f"{spec['id']}-{fmt}.mp4"}


# ---- Pillow parts (real render only) -------------------------------------------------------------
def _font(size):
    from PIL import ImageFont
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def _wrap(draw, text, font, width):
    words, lines, cur = text.split(), [], ""
    for wd in words:
        t = (cur + " " + wd).strip()
        if draw.textlength(t, font=font) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    return lines


def caption_png(text, fmt, path, title=False):
    from PIL import Image, ImageDraw
    f = FORMATS[fmt]
    img = Image.new("RGBA", (f["W"], f["H"]), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size = f["title_font"] if title else f["font"]
    font = _font(size)
    lines = _wrap(d, text, font, f["wrap"])
    lh = int(size * 1.25)
    th = lh * len(lines)
    cy = f["title_y"] if title else f["cap_y"]
    top = cy - th // 2
    maxw = max(d.textlength(ln, font=font) for ln in lines)
    pad = 28
    if title:
        fill_box, fill_txt = None, (20, 20, 24, 255)
    else:
        fill_box, fill_txt = (12, 12, 16, 215), (255, 255, 255, 255)
    if fill_box:
        d.rounded_rectangle([(f["W"] - maxw) / 2 - pad, top - pad * 0.7, (f["W"] + maxw) / 2 + pad, top + th + pad * 0.5],
                            radius=24, fill=fill_box)
    for i, ln in enumerate(lines):
        w = d.textlength(ln, font=font)
        d.text(((f["W"] - w) / 2, top + i * lh), ln, font=font, fill=fill_txt)
    img.save(path)


def card_png(lines, fmt, bg, path):
    from PIL import Image, ImageDraw
    f = FORMATS[fmt]
    x, y, w, h = f["box"]
    img = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(img)
    sizes = [int(f["font"] * 1.5)] + [f["font"]] * (len(lines) - 1)
    total = sum(int(s * 1.5) for s in sizes)
    cy = (h - total) // 2
    for ln, s in zip(lines, sizes):
        font = _font(s)
        tw = d.textlength(ln, font=font)
        d.text(((w - tw) / 2, cy), ln, font=font, fill=(20, 20, 24))
        cy += int(s * 1.5)
    img.save(path)


def render(spec: dict, fmt: str, out_dir: Path, keep: bool = False) -> Path:
    work = Path(tempfile.mkdtemp(prefix=f"media-{fmt}-"))
    try:
        for i, s in enumerate(spec["segments"]):
            if "card" in s:
                card_png(s["card"], fmt, spec.get("bg", "#F5F3EE"), work / f"card{i:02d}-{fmt}.png")
        p = plan(spec, fmt, work, out_dir)
        for cmd in p["steps"]:
            subprocess.run(cmd, check=True)
        lst = work / "concat.txt"
        lst.write_text("".join(f"file '{c}'\n" for c in p["clips"]))
        joined = work / "joined.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy",
                        str(joined)], check=True)
        overlays = []
        if spec.get("title") and FORMATS[fmt]["title_y"]:
            tp = work / "title.png"
            caption_png(spec["title"], fmt, tp, title=True)
            overlays.append((tp, 0, p["duration"]))
        for j, c in enumerate(spec.get("captions") or []):
            cp = work / f"cap{j:02d}.png"
            caption_png(c["text"], fmt, cp)
            overlays.append((cp, float(c["t0"]), float(c["t1"])))
        inputs = ["-i", str(joined)]
        chain, last = [], "[0:v]"
        for k, (png, t0, t1) in enumerate(overlays, 1):
            inputs += ["-i", str(png)]
            lab = f"[v{k}]"
            chain.append(f"{last}[{k}:v]overlay=0:0:enable='between(t,{t0:.3f},{t1:.3f})'{lab}")
            last = lab
        audio = spec.get("audio")
        a_idx = len(overlays) + 1
        if audio:
            inputs += ["-i", str(Path(spec["_base"]) / audio)]
            delay = int(float(spec.get("audio_offset", 0)) * 1000)
            chain.append(f"[{a_idx}:a]adelay={delay}|{delay},apad[a]")
        fc = ";".join(chain) if chain else "[0:v]null[v0]"
        vmap = last if overlays else "[v0]"
        cmd = ["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", fc, "-map", vmap]
        if audio:
            cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "160k"]
        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                "-t", f"{p['duration']:.3f}", str(p["out"])]
        subprocess.run(cmd, check=True)
        return p["out"]
    finally:
        if not keep:
            shutil.rmtree(work, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("--formats", default="vertical,landscape")
    ap.add_argument("--out", default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    spec = load_spec(Path(a.spec))
    out_dir = Path(a.out) if a.out else Path(spec["_base"]).parent / "render"
    out_dir.mkdir(parents=True, exist_ok=True)
    fmts = [f for f in a.formats.split(",") if f]
    if a.dry_run:
        for f in fmts:
            p = plan(spec, f, Path(tempfile.gettempdir()), out_dir)
            print(json.dumps({"format": f, "duration": p["duration"], "steps": len(p["steps"]), "out": str(p["out"])}))
        return 0
    (out_dir / f"{spec['id']}.srt").write_text(srt(spec.get("captions") or []), encoding="utf-8")
    for f in fmts:
        print(render(spec, f, out_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
