"""Create an original test video without downloading third-party media."""
import importlib.util
import json
import sys
from pathlib import Path

project = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("reelunfold", project / "reelunfold/scripts/reelunfold.py")
vv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vv)


def create_demo(destination):
    destination.mkdir(parents=True, exist_ok=True)
    video = destination / "workflow-demo.mp4"
    if video.exists():
        return video
    font = next((str(p).replace("\\", "/").replace(":", r"\:") for p in [
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
    ] if p.is_file()), None)
    colors = ["0x123b52", "0x225741", "0x603047"]
    labels = ["STEP 1 - Open the project", "STEP 2 - Check the data", "STEP 3 - Export the result"]
    command = [vv.tool("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error"]
    for color in colors:
        command += ["-f", "lavfi", "-i", f"color=c={color}:s=1280x720:r=12:d=4"]
    command += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=12"]
    filters = []
    for i, label in enumerate(labels):
        visual = "drawbox=x=70:y=245:w=1140:h=220:color=white@0.1:t=fill"
        if font:
            visual += f",drawtext=fontfile='{font}':text='{label}':fontsize=44:fontcolor=white:x=110:y=320"
        filters.append(f"[{i}:v]{visual}[v{i}]")
    filters.append("[v0][v1][v2]concat=n=3:v=1:a=0[v]")
    command += ["-filter_complex", ";".join(filters), "-map", "[v]", "-map", "3:a",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(video)]
    result = vv.run(command)
    if result.returncode:
        raise RuntimeError(result.stderr)
    video.with_suffix(".vtt").write_text(
        "WEBVTT\n\n"
        "00:00:00.000 --> 00:00:04.000\nStep 1: open the project.\n\n"
        "00:00:04.000 --> 00:00:08.000\nStep 2: check the data.\n\n"
        "00:00:08.000 --> 00:00:12.000\nStep 3: export the result.\n",
        encoding="utf-8",
    )
    return video


if __name__ == "__main__":
    print(json.dumps({"video": str(create_demo(project / "demo"))}, ensure_ascii=False))
