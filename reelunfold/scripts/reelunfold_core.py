"""Local media adapters for ReelUnfold.

The application exchanges ordinary dictionaries with this module so saved
manifests and agent annotations remain independent of media tool versions.
"""
from __future__ import annotations

import argparse
import csv
import io
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]


class VideoError(Exception):
    """An actionable preparation failure, safe to show to the caller."""


def run(args, timeout=180, cwd=None):
    argv = list(map(str, args))
    options = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                   encoding="utf-8", errors="replace", cwd=cwd,
                   timeout=timeout, stdin=subprocess.DEVNULL)
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        return subprocess.run(argv, **options)
    except subprocess.TimeoutExpired as error:
        raise VideoError(f"Media operation exceeded {timeout} seconds; select a shorter range.") from error


def tool(name, required=True):
    setting = "REELUNFOLD_" + name.translate(str.maketrans("-", "_")).upper()
    configured = os.environ.get(setting)
    resolved = shutil.which(configured or name)
    if resolved:
        return str(Path(resolved).resolve())
    if configured and Path(configured).is_file():
        return str(Path(configured).resolve())
    if not configured and os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        locations = [local / "Microsoft/WinGet/Links" / (name + ".exe")]
        if name in {"ffmpeg", "ffprobe"}:
            locations.extend(sorted((local / "Microsoft/WinGet/Packages").glob(
                f"Gyan.FFmpeg*/ffmpeg*/bin/{name}.exe"), reverse=True))
        for location in locations:
            if location.is_file():
                return str(location.resolve())
    if required:
        raise VideoError(f"Install {name} or set {setting} to its executable path.")
    return None


def ytdlp_command():
    interpreter = SKILL_ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if interpreter.exists():
        return [str(interpreter), "-m", "yt_dlp"]
    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    binary = tool("yt-dlp", False)
    if binary:
        return [binary]
    raise VideoError("Run the skill's scripts/setup.py to install yt-dlp.")


def parse_time(value):
    fields = str(value).strip().split(":")
    try:
        if not 1 <= len(fields) <= 3:
            raise ValueError()
        total = Decimal(0)
        for index, field in enumerate(fields):
            number = Decimal(field)
            if not number.is_finite() or number < 0 or (index and number >= 60):
                raise ValueError()
            total = total * 60 + number
        seconds = float(total)
        if not math.isfinite(seconds):
            raise ValueError()
        return seconds
    except (InvalidOperation, ValueError, OverflowError) as error:
        raise argparse.ArgumentTypeError("Expected nonnegative seconds, MM:SS or HH:MM:SS.") from error


def safe_error(raw):
    return re.sub(r"https?://\S+", "[URL]", raw)[-1200:].strip()


def _execute_json(argv, timeout=180):
    result = run(argv, timeout=timeout)
    if result.returncode:
        raise VideoError(safe_error(result.stderr) or "Media tool failed without diagnostics.")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise VideoError("Media tool did not return valid JSON.") from error


def inspect_video(path):
    document = _execute_json([tool("ffprobe"), "-v", "error", "-of", "json",
                              "-show_streams", "-show_format", path])
    video = None
    audio = False
    subtitles = []
    for stream in document.get("streams", []):
        kind = stream.get("codec_type")
        if kind == "audio":
            audio = True
        elif kind == "subtitle":
            subtitles.append(stream["index"])
        elif kind == "video" and video is None and not stream.get("disposition", {}).get("attached_pic"):
            video = stream
    if video is None:
        raise VideoError("The file contains no video stream.")
    try:
        duration = float(document.get("format", {}).get("duration") or video.get("duration", 0))
        origin = float(video.get("start_time", 0))
    except (TypeError, ValueError) as error:
        raise VideoError("The video clock is unavailable.") from error
    if not math.isfinite(duration) or duration <= 0 or not math.isfinite(origin):
        raise VideoError("The video clock is invalid.")
    return dict(duration_seconds=duration, width=video.get("width"), height=video.get("height"),
                video_start_seconds=origin, has_audio=audio, subtitle_streams=subtitles)


class _CaptionText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def parse_captions(text):
    """State machine for timed SRT/WebVTT cues; metadata never becomes dialogue."""
    result, body = [], []
    timing = None
    skip = False

    def finish():
        if timing is None:
            return
        parser = _CaptionText()
        # WebVTT inline timestamps are not HTML tag names.
        parser.feed(re.sub(r"<[0-9][^>]*>", "", " ".join(body)))
        content = " ".join("".join(parser.parts).split())
        begin, stop = timing
        if content and stop > begin:
            if result and result[-1]["text"] == content and begin <= result[-1]["end"] + .1:
                result[-1]["end"] = max(result[-1]["end"], stop)
            else:
                result.append(dict(start=begin, end=stop, text=content))

    for line in (text.lstrip("\ufeff") + "\n\n").splitlines():
        line = line.strip()
        if not line:
            finish()
            timing, body, skip = None, [], False
        elif skip:
            continue
        elif timing is None and line.split(maxsplit=1)[0] in {"NOTE", "STYLE", "REGION"}:
            skip = True
        elif "-->" in line:
            finish()
            timing, body = None, []
            left, right = line.split("-->", 1)
            try:
                timing = (parse_time(left.strip().replace(",", ".")),
                          parse_time(right.split()[0].replace(",", ".")))
            except (argparse.ArgumentTypeError, IndexError):
                skip = True
        elif timing is not None:
            body.append(line)
    return result


def find_sidecar(video, languages):
    names = [video.stem] + [f"{video.stem}.{language.strip()}" for language in languages.split(",")]
    for name in names:
        for extension in ("vtt", "srt"):
            path = video.parent / f"{name}.{extension}"
            if path.is_file():
                return path
    return None


class RemoteSource:
    """One recorded URL with isolated downloader settings and bounded transfers."""
    def __init__(self, url, directory):
        self.url, self.directory = url, directory
        self.command = ytdlp_command()
        self.command.extend(["--ignore-config", "--no-plugin-dirs", "--no-playlist",
                             "--no-progress", "--no-warnings", "--socket-timeout", "30",
                             "--retries", "1", "--extractor-retries", "1"])
        node, deno = tool("node", False), tool("deno", False)
        if node and not deno:
            self.command.extend(["--js-runtimes", f"node:{node}"])
        ffmpeg = tool("ffmpeg", False)
        if ffmpeg:
            self.command.extend(["--ffmpeg-location", str(Path(ffmpeg).parent)])

    def invoke(self, options, timeout):
        return run(self.command + options + ["--", self.url], timeout=timeout)

    def describe(self):
        response = self.invoke(["--dump-single-json", "--skip-download"], 120)
        if response.returncode:
            raise VideoError("Cannot access this video; use an authorized local file. " + safe_error(response.stderr))
        info = json.loads(response.stdout)
        if info.get("is_live") or info.get("_type") in {"playlist", "multi_video"}:
            raise VideoError("Only a single recorded video is supported.")
        return info

    def captions(self, info, languages, warnings):
        for language in map(str.strip, languages.split(",")):
            origin = None
            for field, label in (("subtitles", "platform_manual"), ("automatic_captions", "platform_automatic")):
                if (info.get(field) or {}).get(language):
                    origin = label
                    break
            if origin is None:
                continue
            flag = "--write-subs" if origin == "platform_manual" else "--write-auto-subs"
            reply = self.invoke(["--skip-download", flag, "--sub-langs", language,
                                 "--sub-format", "vtt/srt/best", "-o",
                                 str(self.directory / "captions.%(ext)s")], 120)
            candidates = sorted(self.directory.glob("captions.*"))
            for path in candidates:
                if path.suffix.lower() in {".vtt", ".srt"} and path.stat().st_size:
                    if reply.returncode:
                        warnings.append("Caption downloader reported a partial failure; inspect the available track.")
                    return path, origin
            warnings.append("Could not fetch platform captions; images remain available.")
            return None
        return None

    def video(self):
        receipt = self.directory / "download-path.txt"
        reply = self.invoke(["--format", "bv*[height<=1080]+ba/b[height<=1080]/b",
                             "--merge-output-format", "mp4", "--max-filesize", "500M",
                             "--print-to-file", "after_move:filepath", str(receipt),
                             "--output", str(self.directory / "video.%(ext)s")], 600)
        if not reply.returncode and receipt.is_file():
            for entry in receipt.read_text(encoding="utf-8").splitlines():
                path = Path(entry).resolve()
                if path.parent == self.directory.resolve() and path.is_file() and path.stat().st_size > 0:
                    return path
        raise VideoError("Video download failed (500 MB limit). Use a local file. " + safe_error(reply.stderr))


def fetch_remote(source, destination, args, warnings):
    remote = RemoteSource(source, destination)
    description = remote.describe()
    duration = description.get("duration")
    if args.mode != "captions" and duration is not None and float(duration) > args.max_minutes * 60:
        raise VideoError("Video exceeds --max-minutes; use a local file or increase the limit.")
    metadata = {key: description.get(key) for key in ("id", "title", "description", "uploader", "duration", "extractor")}
    caption = remote.captions(description, args.languages, warnings)
    video = None if args.mode == "captions" else remote.video()
    return video, caption, metadata


def _frame_clock(video):
    """Decode the presentation clock before choosing samples, including VFR media."""
    response = run([tool("ffprobe"), "-v", "error", "-select_streams", "V:0",
                    "-show_frames", "-show_entries", "frame=best_effort_timestamp_time",
                    "-of", "csv=p=0", video], timeout=600)
    if response.returncode:
        raise VideoError("Cannot read frame timestamps: " + safe_error(response.stderr))
    clock = []
    for row in csv.reader(io.StringIO(response.stdout)):
        if not row:
            continue
        try:
            tick = float(row[0])
        except ValueError:
            # Side-data lines may be emitted separately by ffprobe. A frame
            # with an unavailable timestamp cannot safely be indexed.
            if row[0] == "N/A":
                raise VideoError("A decoded frame has no presentation timestamp.")
            continue
        if not math.isfinite(tick) or (clock and tick < clock[-1]):
            raise VideoError("Frame timestamps are not a finite presentation sequence.")
        clock.append(tick)
    if not clock:
        raise VideoError("No decoded video frames were found.")
    return [tick - clock[0] for tick in clock]


def extract_frames(video, output, start, end, budget, width, interval=None):
    clock = _frame_clock(video)
    spacing = interval if interval is not None else (end - start) / budget
    chosen = []
    for number, tick in enumerate(clock):
        if tick >= end or len(chosen) == budget:
            break
        if tick + 1e-9 >= start + len(chosen) * spacing:
            chosen.append((number, tick))
    if not chosen:
        raise VideoError("The selected range contains no video frame.")
    folder = output / "frames"
    folder.mkdir()
    selection = "+".join(f"eq(n\\,{number})" for number, _ in chosen)
    graph = f"select={selection},scale=w='min(iw,{width})':h=-2"
    result = run([tool("ffmpeg"), "-v", "error", "-nostdin", "-i", video,
                  "-map", "0:V:0", "-vf", graph, "-fps_mode", "passthrough",
                  "-q:v", "3", "-frames:v", len(chosen), folder / "frame_%04d.jpg"], timeout=600)
    if result.returncode:
        raise VideoError("Cannot extract selected frames: " + safe_error(result.stderr))
    frames = []
    for index, (_, tick) in enumerate(chosen, 1):
        path = folder / f"frame_{index:04d}.jpg"
        if not path.is_file():
            raise VideoError("The decoder did not produce every selected frame.")
        # Format the recorded time without synthesizing a playback frame rate.
        milliseconds = round(tick * 1000)
        seconds, fraction = divmod(milliseconds, 1000)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        label = f"{hours:02d}:{minutes:02d}:{seconds:02d}.{fraction:03d}"
        frames.append(dict(index=index, time=tick, timestamp=label, path=str(path.resolve())))
    return frames


def build_sheets(frames, output, reading=False):
    if not frames:
        return []
    columns, rows, width, height = (2, 3, 480, 854) if reading else (3, 3, 400, 240)
    capacity = columns * rows
    directory = output / "sheets"
    directory.mkdir()
    reports = []
    # Build each sheet from its explicit frame list, rather than relying on
    # filename discovery or an implicit image-sequence rate.
    for offset in range(0, len(frames), capacity):
        group = frames[offset:offset + capacity]
        command = [tool("ffmpeg"), "-v", "error", "-nostdin"]
        filters, labels = [], []
        for index, frame in enumerate(group):
            command.extend(["-i", frame["path"]])
            label = f"cell{index}"
            filters.append(f"[{index}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                           f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x111827,setsar=1[{label}]")
            labels.append(f"[{label}]")
        if len(group) == 1:
            filters.append(f"{labels[0]}pad={columns*width}:{rows*height}:0:0:color=0x111827[sheet]")
        else:
            positions = "|".join(f"{(i % columns)*width}_{(i // columns)*height}" for i in range(len(group)))
            filters.append("".join(labels) + f"xstack=inputs={len(group)}:layout={positions}:fill=0x111827,"
                           f"pad={columns*width}:{rows*height}:0:0:color=0x111827[sheet]")
        path = directory / f"sheet_{len(reports)+1:02d}.jpg"
        command.extend(["-filter_complex", ";".join(filters), "-map", "[sheet]",
                        "-frames:v", "1", "-q:v", "3", str(path)])
        response = run(command)
        if response.returncode:
            return []
        reports.append(dict(path=str(path.resolve()), frames=[frame["index"] for frame in group]))
    return reports
