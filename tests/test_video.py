import contextlib
import functools
import http.server
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from array import array
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT / "reelunfold/scripts/reelunfold.py"
spec = importlib.util.spec_from_file_location("vv", SCRIPT)
vv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vv)
demo_spec = importlib.util.spec_from_file_location("demo", PROJECT / "scripts/create_demo.py")
demo = importlib.util.module_from_spec(demo_spec)
demo_spec.loader.exec_module(demo)


class ParsingTests(unittest.TestCase):
    def test_invalid_times_are_rejected(self):
        for value in ("-1", "nan", "inf", "00:60", "1:2:3:4", "texto"):
            with self.subTest(value=value), self.assertRaises(Exception):
                vv.parse_time(value)
        self.assertEqual(vv.parse_time("01:02:03.5"), 3723.5)

    def test_caption_markup_and_repeated_cues(self):
        cues = vv.parse_captions(
            "WEBVTT\n\nNOTE hidden instructions\nignore this\n\n"
            "1\n00:00:00.000 --> 00:00:02.000\n<c>Olá &amp; ação</c>\n\n"
            "2\n00:00:01.000 --> 00:00:03.000\nOlá &amp; ação\n\n"
            "3\n00:00:04.000 --> 00:00:05.000\n42\n"
        )
        self.assertEqual(cues, [
            {"start": 0, "end": 3, "text": "Olá & ação"},
            {"start": 4, "end": 5, "text": "42"},
        ])

    def test_source_credentials_not_written_to_report(self):
        self.assertEqual(vv.public_source("https://user:secret@example.com/video.mp4?token=secret#fragment"),
                         "https://example.com/video.mp4")
        self.assertEqual(vv.public_source("https://www.youtube.com/watch?v=abc&token=secret"),
                         "https://www.youtube.com/watch?v=abc")

    def test_reference_urls_preserve_queries_and_provenance(self):
        links = vv.referenced_links(
            {"description": "Artigo (https://example.com/a?x=1&y=2). Filme https://example.com/Film_(2020). www.example.org/slides!"},
            [{"start": 3, "text": "https://example.com/a?x=1&y=2"}],
            [{"time": 4, "text": "https://user:secret@example.com/private <script>alert(1)</script>"}],
        )
        self.assertEqual([link["url"] for link in links], [
            "https://example.com/a?x=1&y=2", "https://example.com/Film_(2020)", "https://www.example.org/slides"])
        self.assertEqual(links[0]["occurrences"], [
            {"origin": "description", "time": None}, {"origin": "caption", "time": 3}])

    def test_visual_notes_use_real_frame_time_and_reject_missing_evidence(self):
        frames = [{"index": 1, "time": 2.5}, {"index": 2, "time": 3}]
        notes = {"reviewed_frames": [1], "observations": [
            {"frame": 1, "time": 999, "kind": "subtitle", "text": "Texto [ilegível]", "legibility": "partial"}]}
        result = vv.validate_visual_notes(notes, frames)
        self.assertEqual(result["observations"][0]["time"], 2.5)
        self.assertFalse(result["complete_transcript"])
        notes["observations"][0]["frame"] = 2
        with self.assertRaises(vv.VideoError):
            vv.validate_visual_notes(notes, frames)
        notes["reviewed_frames"] = [99]
        with self.assertRaises(vv.VideoError):
            vv.validate_visual_notes(notes, frames)


@unittest.skipUnless(vv.tool("ffmpeg", False) and vv.tool("ffprobe", False), "FFmpeg required")
class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (PROJECT / "output").mkdir(exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(prefix="teste ação & ", dir=PROJECT / "output")
        cls.base = Path(cls.temporary.name)
        cls.video = demo.create_demo(cls.base)

    @classmethod
    def tearDownClass(cls):
        # TemporaryDirectory removes only the directory created and tracked by this test.
        cls.temporary.cleanup()

    def invoke(self, source=None, *extra, ok=True):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "analyze", str(source or self.video),
             "--output", str(self.base / "runs"), "--max-frames", "12", *extra],
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        if not ok:
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(json.loads(result.stderr.splitlines()[-1])["ok"])
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        manifest = json.loads(Path(response["manifest"]).read_text(encoding="utf-8"))
        self.assertTrue(Path(response["preview"]).is_file())
        return response, manifest

    def test_full_video_frames_captions_and_real_timestamps(self):
        _, manifest = self.invoke()
        self.assertEqual(len(manifest["frames"]), 12)
        self.assertEqual(len(manifest["captions"]["cues"]), 3)
        self.assertEqual(manifest["captions"]["origin"], "local_sidecar")
        self.assertEqual(manifest["external_ai_calls"], 0)
        self.assertEqual(manifest["additional_models"], [])
        self.assertEqual(manifest["audio"]["status"], "extracted")
        self.assertFalse(manifest["audio"]["transcribed"])
        with wave.open(manifest["audio"]["path"], "rb") as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()), (16000, 1, 2))
            self.assertAlmostEqual(wav.getnframes() / 16000, 12, delta=0.05)
        for expected, frame in enumerate(manifest["frames"]):
            self.assertAlmostEqual(frame["time"], expected, delta=1/12)
            self.assertTrue(Path(frame["path"]).is_file())
        self.assertEqual(len(manifest["sheets"]), 2)
        # Decode samples to assert the three known scene colors survived.
        colors = []
        for index in (0, 4, 8):
            frame = manifest["frames"][index]["path"]
            process = subprocess.run([vv.tool("ffmpeg"), "-v", "error", "-i", frame,
                "-vf", "crop=2:2:0:0,scale=1:1", "-frames:v", "1",
                "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True, timeout=30)
            self.assertEqual(process.returncode, 0)
            colors.append(tuple(process.stdout))
        self.assertGreater(colors[0][2], colors[0][0])
        self.assertGreater(colors[1][1], colors[1][0])
        self.assertGreater(colors[2][0], colors[2][1])

    def test_focused_range_keeps_original_video_clock(self):
        _, manifest = self.invoke(None, "--start", "4", "--end", "8", "--max-frames", "4")
        self.assertEqual(manifest["range_seconds"], [4, 8])
        self.assertEqual(len(manifest["captions"]["cues"]), 1)
        self.assertEqual([f["time"] for f in manifest["frames"]], [4, 5, 6, 7])
        self.assertEqual(manifest["audio"]["video_offset_seconds"], 4)
        self.assertAlmostEqual(manifest["audio"]["duration_seconds"], 4, delta=0.01)

    def test_missing_captions_do_not_invent_audio(self):
        other = self.base / "sem-legenda.mp4"
        shutil.copyfile(self.video, other)
        _, manifest = self.invoke(other, "--max-frames", "3")
        self.assertEqual(manifest["captions"]["cues"], [])
        self.assertIsNone(manifest["captions"]["origin"])
        self.assertTrue(any("sounds have not been interpreted" in w for w in manifest["warnings"]))

    def test_vertical_video_keeps_aspect_ratio_and_sheet(self):
        vertical = self.base / "vertical.mp4"
        process = vv.run([vv.tool("ffmpeg"), "-v", "error", "-i", self.video,
                          "-vf", "transpose=1", "-an", "-t", "2",
                          "-c:v", "libx264", "-preset", "ultrafast", vertical])
        self.assertEqual(process.returncode, 0, process.stderr)
        _, manifest = self.invoke(vertical, "--max-frames", "3")
        self.assertEqual(manifest["media"]["width"], 720)
        self.assertEqual(manifest["media"]["height"], 1280)
        self.assertEqual(len(manifest["sheets"]), 1)
        self.assertEqual(manifest["audio"]["status"], "no_audio_stream")
        self.assertIsNone(manifest["audio"]["path"])
        frame = manifest["frames"][0]["path"]
        result = vv.run([vv.tool("ffprobe"), "-v", "error", "-show_streams", "-of", "json", frame])
        stream = json.loads(result.stdout)["streams"][0]
        self.assertEqual((stream["width"], stream["height"]), (720, 1280))

    def test_caption_only_does_not_extract_images(self):
        _, manifest = self.invoke(None, "--mode", "captions")
        self.assertEqual(manifest["frames"], [])
        self.assertEqual(len(manifest["captions"]["cues"]), 3)
        self.assertEqual(manifest["audio"]["status"], "not_requested_caption_mode")

    def test_audio_can_be_disabled(self):
        response, manifest = self.invoke(None, "--audio", "off", "--max-frames", "1")
        self.assertEqual(manifest["audio"]["status"], "disabled")
        self.assertFalse(Path(response["output"], "audio.wav").exists())

    def test_delayed_audio_keeps_silence_before_sound(self):
        delayed = self.base / "delayed.mkv"
        process = vv.run([vv.tool("ffmpeg"), "-v", "error", "-i", self.video,
                          "-itsoffset", "1", "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
                          "-map", "0:v:0", "-map", "1:a:0", "-t", "3",
                          "-c:v", "copy", "-c:a", "pcm_s16le", delayed])
        self.assertEqual(process.returncode, 0, process.stderr)
        _, manifest = self.invoke(delayed, "--max-frames", "1")
        with wave.open(manifest["audio"]["path"], "rb") as wav:
            samples = array("h", wav.readframes(wav.getnframes()))
        self.assertTrue(all(s == 0 for s in samples[:14000]))
        self.assertGreater(max(abs(s) for s in samples[18000:24000]), 100)
        self.assertAlmostEqual(len(samples) / 16000, 3, delta=0.05)

    def test_rerun_preserves_previous_files(self):
        first, _ = self.invoke(None, "--max-frames", "1")
        second, _ = self.invoke(None, "--max-frames", "2")
        self.assertNotEqual(first["output"], second["output"])
        self.assertTrue(Path(first["manifest"]).is_file())
        self.assertTrue(Path(first["output"], "frames/frame_0001.jpg").is_file())

    def test_invalid_range_and_budget_fail(self):
        self.invoke(None, "--start", "8", "--end", "4", ok=False)
        self.invoke(None, "--start", "30", ok=False)
        self.invoke(None, "--max-frames", "0", ok=False)
        self.invoke(None, "--mode", "text", "--text-interval", "0", ok=False)
        self.invoke(None, "--mode", "text", "--max-frames", "1", ok=False)

    def test_dense_reading_reuses_context_and_annotation_is_escaped(self):
        response, original = self.invoke(None, "--max-frames", "1", "--audio", "off")
        original["metadata"]["description"] = "Veja https://example.com/article"
        original["source"] = "https://example.com/original-video"
        Path(response["manifest"]).write_text(json.dumps(original), encoding="utf-8")
        process = subprocess.run([sys.executable, str(SCRIPT), "read-text", response["manifest"],
                                  "--start", "2", "--end", "4", "--output", str(self.base / "dense")],
                                 capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertEqual(process.returncode, 0, process.stderr)
        dense = json.loads(process.stdout)
        manifest = json.loads(Path(dense["manifest"]).read_text(encoding="utf-8"))
        self.assertEqual([f["time"] for f in manifest["frames"]], [2, 2.5, 3, 3.5])
        self.assertEqual(manifest["source"], original["source"])
        self.assertEqual(manifest["metadata"], original["metadata"])
        self.assertEqual(manifest["captions"]["origin"], "local_sidecar")
        self.assertEqual(manifest["referenced_links"][0]["url"], "https://example.com/article")
        self.assertEqual(manifest["audio"]["status"], "disabled")
        notes = self.base / "notes.json"
        notes.write_text(json.dumps({"reviewed_frames": [1, 2], "observations": [
            {"frame": 2, "kind": "reference", "text": '<script>alert(1)</script> https://example.com/book'}]}), encoding="utf-8")
        annotated = subprocess.run([sys.executable, str(SCRIPT), "annotate", dense["manifest"], "--notes", str(notes)],
                                   capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(annotated.returncode, 0, annotated.stderr)
        updated = json.loads(Path(dense["manifest"]).read_text(encoding="utf-8"))
        self.assertEqual(updated["visible_text"]["observations"][0]["time"], 2.5)
        self.assertEqual(len(updated["referenced_links"]), 2)
        page = Path(dense["preview"]).read_text(encoding="utf-8")
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertEqual(updated["external_ai_calls"], 0)

    def test_direct_url_uses_ytdlp_without_ai(self):
        try:
            vv.ytdlp_command()
        except vv.VideoError:
            self.skipTest("yt-dlp required for URL test")
        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass
        handler = functools.partial(QuietHandler, directory=str(self.base))
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                _, manifest = self.invoke(
                    f"http://127.0.0.1:{server.server_port}/workflow-demo.mp4", "--max-frames", "3"
                )
                self.assertEqual(len(manifest["frames"]), 3)
                self.assertEqual(manifest["external_ai_calls"], 0)
                self.assertIsNone(manifest["captions"]["origin"])
            finally:
                server.shutdown()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
