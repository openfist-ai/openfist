"""watch_run.py -- wishlist D2 (REQUIREMENTS 11fj.19): watching a run -- change over time, in one picture.

A vision model reads one image; a run (an install, a test window, a game's loading, a recording) is a change over time.
`contact_sheet` turns time into one picture: frames at even times, each labelled with its time, in a grid read left to
right, top to bottom. The source is either

  screen   -- this PC's screen, watched now: `frames` screenshots across `seconds` (up to 2 minutes), or
  video    -- a file the agent may read: `frames` stills at even times between `start` and `end` (ffmpeg, one fast seek
              per frame), the file's own length from ffprobe.

The answer is the sheet (JPEG, base64) and the time of every tile, for the service to ask the resident vision model
about what happened. Nothing leaves the PC.
"""
from __future__ import annotations

import base64
import io
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from pydantic import Field, model_validator

import file_tools as FT
import tool_specs
from job_tools import ToolError
from pc_admin import _run

_PORTS: Dict[str, Any] = {"grab": None, "sleep": time.sleep, "clock": time.monotonic}
MAX_SCREEN_SECONDS = 120


def configure(grab: Callable[[Optional[Tuple[int, int, int, int]], bool], Any]) -> None:
    _PORTS["grab"] = grab


def clock(seconds: float) -> str:
    s = int(round(max(0.0, float(seconds))))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def times(start: float, end: float, n: int) -> List[float]:
    """n even times from start to end, both ends included (one frame: the middle)."""
    if n <= 1 or end <= start:
        return [round((start + max(start, end)) / 2.0, 3)]
    step = (end - start) / float(n - 1)
    return [round(start + i * step, 3) for i in range(n)]


def sheet(images: List[Any], labels: List[str], columns: int = 4, width: int = 480) -> Any:
    """The grid: each frame scaled to `width`, its label in a dark band on its top-left corner. Pure (PIL only)."""
    from PIL import Image, ImageDraw, ImageFont
    if not images:
        raise ToolError(422, "no frames to put on the sheet")
    cols = max(1, min(int(columns), len(images)))
    scaled = []
    for im in images:
        im = im.convert("RGB") if im.mode != "RGB" else im
        h = max(1, int(im.height * width / float(im.width)))
        scaled.append(im.resize((width, h)))
    cell_h = max(im.height for im in scaled)
    rows = (len(scaled) + cols - 1) // cols
    gap = 6
    out = Image.new("RGB", (cols * width + (cols - 1) * gap, rows * cell_h + (rows - 1) * gap), (24, 24, 24))
    draw = ImageDraw.Draw(out)
    try:
        font = ImageFont.truetype("arial.ttf", 20)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    for i, (im, label) in enumerate(zip(scaled, labels)):
        x, y = (i % cols) * (width + gap), (i // cols) * (cell_h + gap)
        out.paste(im, (x, y))
        text = f"{i + 1}  {label}"
        tw = draw.textlength(text, font=font) if hasattr(draw, "textlength") else 10 * len(text)
        draw.rectangle([x, y, x + tw + 12, y + 26], fill=(0, 0, 0))
        draw.text((x + 6, y + 3), text, fill=(255, 230, 0), font=font)
    return out


def _jpeg(image: Any, quality: int = 72) -> str:
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class SheetArgs(tool_specs.ToolArgs):
    source: Literal["screen", "video"] = "screen"
    path: str = Field("", description="video: the file")
    seconds: float = Field(30, gt=0, le=MAX_SCREEN_SECONDS, description="screen: how long to watch")
    start: str = Field("", description="video: from (1:05 or 65.5); default the start")
    end: str = Field("", description="video: to; default the end")
    frames: int = Field(12, ge=2, le=24)
    columns: int = Field(4, ge=1, le=6)
    width: int = Field(480, ge=160, le=960, description="each tile's width in pixels")

    @model_validator(mode="after")
    def _needs(self) -> "SheetArgs":
        if self.source == "video" and not self.path.strip():
            raise ValueError("a video sheet needs the file's path")
        return self


def _screen(a: SheetArgs) -> Tuple[List[Any], List[float]]:
    grab = _PORTS.get("grab")
    if not callable(grab):
        raise ToolError(503, "the screen is not configured on this agent")
    when = times(0.0, float(a.seconds), a.frames)
    began = _PORTS["clock"]()
    shots, at = [], []
    for t in when:
        wait = t - (_PORTS["clock"]() - began)
        if wait > 0:
            _PORTS["sleep"](wait)
        shots.append(grab(None, False))
        at.append(round(_PORTS["clock"]() - began, 1))
    return shots, at


def _video(a: SheetArgs) -> Tuple[List[Any], List[float], float, str]:
    from PIL import Image
    import media_tools
    if not shutil.which("ffmpeg"):
        raise ToolError(404, "ffmpeg is not installed on this PC (the package tool can install it: winget id Gyan.FFmpeg)")
    src = FT.ctx().resolve_read(a.path)
    if not src.is_file():
        raise ToolError(404, f"no file {src}")
    length = float(media_tools.probe(src).get("duration_seconds") or 0)
    start = media_tools.seconds(a.start) if a.start else 0.0
    end = min(length, media_tools.seconds(a.end)) if a.end and length else (media_tools.seconds(a.end) if a.end else length)
    if length and start >= length:
        raise ToolError(422, f"the video is {clock(length)} long; {a.start} is past its end")
    # the very last instants often have no frame to decode (measured 11-30: a 20 s clip's still at 19.95 s came back empty)
    end = max(start, end - min(0.5, 0.05 + 0.02 * max(0.0, end - start))) if end else start
    when = times(start, end, a.frames)
    frames, at, last_err = [], [], ""
    with tempfile.TemporaryDirectory(prefix="of-sheet-") as tmp:
        for i, t in enumerate(when):
            out = Path(tmp) / f"f{i:02d}.png"
            code, _so, err = _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1",
                                   "-vf", f"scale={int(a.width)}:-2", "-y", str(out)], timeout=120.0)
            if code != 0 or not out.is_file():
                last_err = str(err or "")
                continue                                   # a frame that will not decode is skipped, the sheet says which remain
            with Image.open(out) as im:
                frames.append(im.copy())
            at.append(t)
    if not frames:
        raise ToolError(400, "ffmpeg could not read a frame from " + src.name + (f": {last_err.strip()[-300:]}" if last_err else ""))
    return frames, at, length, str(src)


@tool_specs.register("contact_sheet", SheetArgs, "Watch a run: frames of the screen (watched now, up to 2 minutes) or of a video file, "
                     "at even times, labelled with their time, in one grid image -- for a vision model to say what changed.",
                     group="screen", read_only=True)
def contact_sheet(a: SheetArgs) -> Dict[str, Any]:
    if a.source == "screen":
        frames, at = _screen(a)
        length, src = float(a.seconds), "screen"
    else:
        frames, at, length, src = _video(a)
    image = sheet(frames, [clock(t) for t in at], columns=a.columns, width=a.width)
    if image.width > 2400:
        image = image.resize((2400, max(1, int(image.height * 2400 / float(image.width)))))
    return {"ok": True, "source": a.source, "path": "" if src == "screen" else src, "frames": len(frames), "times": at,
            "labels": [clock(t) for t in at], "duration_seconds": round(length, 3), "columns": min(a.columns, len(frames)),
            "image_base64": _jpeg(image), "mime_type": "image/jpeg", "size": list(image.size)}
