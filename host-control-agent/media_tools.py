"""media_tools.py -- wishlist H5 (REQUIREMENTS 11fc): ffmpeg recipes as one tool with presets.

Cutting a clip, making a GIF, pulling the audio out, grabbing frames or a thumbnail, shrinking a video for a
message: things a person does with a video editor or a one-line ffmpeg they have to look up. One tool, `media`, with
presets; the argv is built here (never a shell line), inputs are read and outputs written through the agent's file
plane (roots, the owner's words, the permission door -- 11cg, 11fa), and an output that already exists is kept unless
overwrite is asked for. `info` is ffprobe's answer, structured.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import Field, model_validator

import file_tools as FT
import tool_specs
from job_tools import ToolError
from pc_admin import _run

PRESETS = ("info", "cut", "encode", "shrink", "extract_audio", "frames", "gif", "thumbnail", "concat", "resize", "mute", "speed", "rotate")
_TIME_RE = re.compile(r"^(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?$|^\d+(?:\.\d+)?$")


class MediaArgs(tool_specs.ToolArgs):
    preset: Literal["info", "cut", "encode", "shrink", "extract_audio", "frames", "gif", "thumbnail", "concat", "resize", "mute",
                    "speed", "rotate"] = "info"
    input: str = ""
    inputs: List[str] = Field(default_factory=list, description="concat: the files to join, in order")
    output: str = Field("", description="where to write; default: beside the input with the preset in the name")
    start: str = Field("", description="cut/gif/thumbnail: a time like 1:05 or 65.5")
    end: str = ""
    duration: str = ""
    fps: float = Field(0, ge=0, le=120)
    width: int = Field(0, ge=0, le=7680)
    crf: int = Field(0, ge=0, le=51, description="encode/shrink quality: lower is better (23 default, 28 for shrink)")
    audio_format: Literal["mp3", "m4a", "wav", "flac", "ogg"] = "mp3"
    factor: float = Field(1.0, gt=0.25, le=4.0, description="speed: 2 = twice as fast")
    degrees: Literal[90, 180, 270] = 90
    overwrite: bool = False

    @model_validator(mode="after")
    def _needs(self) -> "MediaArgs":
        if self.preset == "concat":
            if len(self.inputs) < 2:
                raise ValueError("concat needs two or more inputs")
        elif not self.input.strip():
            raise ValueError(f"{self.preset} needs an input file")
        for t in (self.start, self.end, self.duration):
            if t and not _TIME_RE.match(t.strip()):
                raise ValueError(f"{t!r} is not a time (use 1:05, 01:02:03 or 65.5)")
        if self.preset == "cut" and not (self.start or self.end or self.duration):
            raise ValueError("cut needs start, end or duration")
        return self


def default_output(src: Path, preset: str, audio_format: str = "mp3") -> Path:
    ext = {"extract_audio": "." + audio_format, "gif": ".gif", "thumbnail": ".jpg", "frames": "", "encode": ".mp4", "shrink": ".mp4"}.get(preset, src.suffix or ".mp4")
    if preset == "frames":
        return src.parent / f"{src.stem}_frames"
    return src.with_name(f"{src.stem}_{preset}{ext}")


def seconds(t: str) -> float:
    """'1:05' -> 65.0, '01:02:03.5' -> 3723.5, '65.5' -> 65.5."""
    total = 0.0
    for part in str(t or "0").strip().split(":"):
        total = total * 60 + float(part or 0)
    return total


def _span(a: "MediaArgs") -> List[str]:
    """How long to take, from the start: 'from 1:00 to 1:30' is thirty seconds (with -ss before -i, ffmpeg counts -to from
    the cut, not from the film's start -- a bare -to would take ninety)."""
    if a.end:
        length = seconds(a.end) - seconds(a.start)
        if length <= 0:
            raise ToolError(400, f"the end ({a.end}) is not after the start ({a.start or '0'})")
        return ["-t", f"{length:.3f}"]
    return ["-t", f"{seconds(a.duration):.3f}"] if a.duration else []


def media_argv(a: MediaArgs, src: Optional[Path], out: Path, list_file: Optional[Path] = None) -> List[str]:
    """ffmpeg's argv for the preset -- a list, never a shell line."""
    ff = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y" if a.overwrite else "-n"]
    seek = (["-ss", a.start] if a.start else [])
    span = _span(a)
    scale = f"scale={a.width}:-2" if a.width else ""
    s = str(src) if src else ""
    if a.preset == "cut":
        # re-encoded, so the cut is where he said and not at the nearest keyframe (a stream copy can be seconds off)
        return ff + seek + ["-i", s] + span + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "192k",
                                               "-movflags", "+faststart", str(out)]
    if a.preset in ("encode", "shrink"):
        crf = a.crf or (28 if a.preset == "shrink" else 23)
        vf = ["-vf", scale or ("scale='min(1280,iw)':-2" if a.preset == "shrink" else "")] if (scale or a.preset == "shrink") else []
        return ff + ["-i", s] + vf + ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)]
    if a.preset == "extract_audio":
        codec = {"mp3": ["-c:a", "libmp3lame", "-q:a", "2"], "m4a": ["-c:a", "aac", "-b:a", "192k"], "wav": ["-c:a", "pcm_s16le"],
                 "flac": ["-c:a", "flac"], "ogg": ["-c:a", "libvorbis", "-q:a", "5"]}[a.audio_format]
        return ff + ["-i", s, "-vn"] + codec + [str(out)]
    if a.preset == "frames":
        return ff + seek + ["-i", s] + span + ["-vf", ",".join(x for x in (f"fps={a.fps or 1}", scale) if x), str(out / "frame_%05d.png")]
    if a.preset == "gif":
        w = a.width or 480
        filt = f"fps={a.fps or 12},scale={w}:-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse"
        return ff + seek + ["-i", s] + (span or ["-t", "10"]) + ["-filter_complex", filt, "-loop", "0", str(out)]
    if a.preset == "thumbnail":
        return ff + ["-ss", a.start or "1", "-i", s, "-frames:v", "1"] + (["-vf", scale] if scale else []) + ["-q:v", "2", str(out)]
    if a.preset == "concat":
        return ff + ["-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(out)]
    if a.preset == "resize":
        return ff + ["-i", s, "-vf", scale or "scale=1280:-2", "-c:a", "copy", str(out)]
    if a.preset == "mute":
        return ff + ["-i", s, "-c:v", "copy", "-an", str(out)]
    if a.preset == "speed":
        atempo = []
        f = a.factor
        while f > 2.0:
            atempo.append("atempo=2.0")
            f /= 2.0
        while f < 0.5:
            atempo.append("atempo=0.5")
            f /= 0.5
        atempo.append(f"atempo={f:.4f}")
        return ff + ["-i", s, "-filter_complex", f"[0:v]setpts={1 / a.factor:.4f}*PTS[v];[0:a]{','.join(atempo)}[a]", "-map", "[v]", "-map", "[a]", str(out)]
    if a.preset == "rotate":
        vf = {90: "transpose=1", 180: "transpose=1,transpose=1", 270: "transpose=2"}[a.degrees]
        return ff + ["-i", s, "-vf", vf, "-c:a", "copy", str(out)]
    raise ToolError(400, f"unknown preset {a.preset}")


def probe(path: Path) -> Dict[str, Any]:
    code, out, err = _run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)], timeout=60)
    if code != 0:
        raise ToolError(400, f"ffprobe could not read {path.name}: {err.strip()[:300]}")
    data = json.loads(out or "{}")
    fmt = data.get("format") or {}
    streams = []
    for s in data.get("streams") or []:
        streams.append({k: s.get(k) for k in ("index", "codec_type", "codec_name", "width", "height", "r_frame_rate", "sample_rate", "channels", "bit_rate") if s.get(k) is not None})
    return {"path": str(path), "format": fmt.get("format_long_name") or fmt.get("format_name"), "duration_seconds": round(float(fmt.get("duration") or 0), 3),
            "size_bytes": int(fmt.get("size") or 0), "bit_rate": int(fmt.get("bit_rate") or 0), "streams": streams}


@tool_specs.register("media", MediaArgs, "Video and audio with ffmpeg presets: info, cut (start/end), encode, shrink (for sending), "
                     "extract_audio, frames, gif, thumbnail, concat, resize, mute, speed, rotate. Writes beside the input unless an output is given.",
                     group="media")
def media(a: MediaArgs) -> Dict[str, Any]:
    if not shutil.which("ffmpeg"):
        raise ToolError(404, "ffmpeg is not installed on this PC (the package tool can install it: winget id Gyan.FFmpeg)")
    c = FT.ctx()
    if a.preset == "concat":
        srcs = [c.resolve_read(p) for p in a.inputs]
        for p in srcs:
            if not p.is_file():
                raise ToolError(404, f"no file {p}")
        src = srcs[0]
    else:
        src = c.resolve_read(a.input)
        if not src.is_file():
            raise ToolError(404, f"no file {src}")
    if a.preset == "info":
        return {"ok": True, "preset": "info", **probe(src)}
    out = c.resolve_write(a.output) if a.output else c.resolve_write(str(default_output(src, a.preset, a.audio_format)))
    if a.preset == "frames":
        out.mkdir(parents=True, exist_ok=True)
    elif out.exists() and not a.overwrite:
        raise ToolError(409, f"{out} already exists; say overwrite to replace it", path=str(out))
    list_file = None
    if a.preset == "concat":
        list_file = out.with_suffix(".concat.txt")
        list_file.write_text("".join("file '" + str(p).replace("'", "'\\''") + "'\n" for p in srcs), encoding="utf-8")
    argv = media_argv(a, src, out, list_file)
    try:
        code, so, err = _run(argv, timeout=1800.0)
    finally:
        if list_file and list_file.exists():
            list_file.unlink()
    if code != 0:
        raise ToolError(400, f"ffmpeg failed: {err.strip()[-600:]}", command=" ".join(argv))
    result: Dict[str, Any] = {"ok": True, "preset": a.preset, "input": str(src), "output": str(out), "command": " ".join(argv)}
    if a.preset == "frames":
        frames = sorted(out.glob("frame_*.png"))
        result.update(frames=len(frames), first=str(frames[0]) if frames else "")
    elif out.is_file():
        result["size_bytes"] = out.stat().st_size
        if out.suffix.lower() not in (".jpg", ".png"):
            try:
                result["duration_seconds"] = probe(out)["duration_seconds"]
            except ToolError:
                pass
    return result
