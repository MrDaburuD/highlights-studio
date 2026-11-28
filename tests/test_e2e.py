"""
Интеграционный тест на синтетических видео: нужен только ffmpeg.
WhisperX и анализ звука не запускаются (расшифровка подставлена).
"""

import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import helpers

CANDIDATES = {"candidates": [
    {"id": "candidate_001", "start": 3.0, "end": 12.0, "score": 40,
     "text": "привет мир", "core_start_audio": 6.0},
    {"id": "candidate_002", "start": 16.0, "end": 24.0, "score": 55,
     "text": "через границу файлов", "core_start_audio": 19.0},
]}

TRANSCRIPT = {"segments": [{"words": [
    {"word": "привет", "start": 4.0, "end": 4.5},
    {"word": "мир.", "start": 4.6, "end": 5.0},
    {"word": "через", "start": 17.0, "end": 17.4},
    {"word": "границу", "start": 17.5, "end": 18.1},
]}]}


def run(*args):
    return subprocess.run(
        [sys.executable, *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", cwd=helpers.ROOT,
    )


def probe(path, entries):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", entries, "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    return out.stdout.strip()


@unittest.skipUnless(helpers.HAS_FFMPEG, "ffmpeg не найден")
class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls._tmp.name)

        # игра и вебка записаны двумя кусками: 20 с + 12 с
        helpers.make_video(cls.dir / "game_1.mkv", 20, "640x360", 30, 440)
        helpers.make_video(cls.dir / "game_2.mkv", 12, "640x360", 30, 440)
        helpers.make_video(cls.dir / "cam_1.mkv", 20, "640x360", 30, 300, "smptebars")
        helpers.make_video(cls.dir / "cam_2.mkv", 12, "640x360", 30, 300, "smptebars")

        (cls.dir / "cands.json").write_text(json.dumps(CANDIDATES), encoding="utf-8")
        (cls.dir / "tr.json").write_text(json.dumps(TRANSCRIPT, ensure_ascii=False), encoding="utf-8")

        cls.game = [cls.dir / "game_1.mkv", cls.dir / "game_2.mkv"]
        cls.cam = [cls.dir / "cam_1.mkv", cls.dir / "cam_2.mkv"]

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_1_horizontal_pip_with_srt(self):
        result = run(
            helpers.SCRIPTS / "render_clips.py", "horizontal", "--layout", "pip",
            "--game-parts", *self.game, "--cam-parts", *self.cam,
            "--candidates", self.dir / "cands.json", "--out-dir", self.dir / "h",
            "--cut-output", self.dir / "cut.mp4",
            "--transcript", self.dir / "tr.json", "--srt-output", self.dir / "cut.srt",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        duration = float(probe(self.dir / "cut.mp4", "format=duration"))
        self.assertAlmostEqual(duration, 17.0, delta=0.5)   # 9 + 8 секунд

        srt = (self.dir / "cut.srt").read_text(encoding="utf-8-sig")
        self.assertIn("привет мир.", srt)
        self.assertIn("через границу", srt)

    def test_2_vertical_sources_layout(self):
        result = run(
            helpers.SCRIPTS / "render_clips.py", "vertical", "--layout", "sources",
            "--game-parts", *self.game, "--cam-parts", *self.cam,
            "--candidates", self.dir / "cands.json", "--out-dir", self.dir / "v",
            "--srt-dir", self.dir / "v", "--transcript", self.dir / "tr.json",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        for name in ("candidate_001", "candidate_002"):
            video = self.dir / "v" / f"{name}.mp4"
            self.assertEqual(probe(video, "stream=width,height").splitlines()[0], "1080,1920")
            self.assertTrue((self.dir / "v" / f"{name}.srt").is_file())

    def test_3_odd_zone_heights_are_rejected(self):
        result = run(
            helpers.SCRIPTS / "render_clips.py", "vertical", "--layout", "sources",
            "--game-parts", *self.game, "--cam-parts", *self.cam,
            "--candidates", self.dir / "cands.json", "--out-dir", self.dir / "bad",
            "--srt-dir", self.dir / "bad", "--transcript", self.dir / "tr.json",
            "--top-h", "1265", "--cam-h", "655",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("чётн", result.stdout + result.stderr)

    def test_4_resolve_project_structure(self):
        out = self.dir / "res"
        result = run(
            helpers.SCRIPTS / "make_resolve_project.py",
            "--all", self.dir / "cands.json", "--selected", self.dir / "cands.json",
            "--tiktoks", self.dir / "cands.json", "--out-dir", out,
            "--game-parts", *self.game, "--cam-parts", *self.cam,
            "--transcript", self.dir / "tr.json", "--watermark-text", "@test",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        for name in ("highlights.fcpxml", "tiktoks.fcpxml", "candidates_overview.csv",
                     "README_resolve.txt", "watermark.png"):
            self.assertTrue((out / name).is_file(), name)

        self.assertEqual(len(list((out / "subtitles").glob("*.srt"))), 5)

        for name in ("highlights.fcpxml", "tiktoks.fcpxml"):
            self.check_fcpxml(out / name)

    def check_fcpxml(self, path):
        def value(text):
            num, den = text[:-1].split("/")
            return Fraction(int(num), int(den))

        root = ET.parse(path).getroot()
        resources = {e.get("id") for e in root.find("resources")}
        order = ["adjust-conform", "adjust-transform", "asset-clip", "video", "marker"]

        for element in root.iter():
            if element.tag != "format" and element.get("ref"):
                self.assertIn(element.get("ref"), resources)

        watermarks = 0

        for project in root.iter("project"):
            sequence = project.find("sequence")
            position = Fraction(0)

            for clip in sequence.find("spine"):
                self.assertEqual(value(clip.get("offset")), position)
                duration = value(clip.get("duration"))
                position += duration

                tags = [child.tag for child in clip]
                indexes = [order.index(tag) for tag in tags]
                self.assertEqual(indexes, sorted(indexes), tags)

                for child in clip.findall("asset-clip") + clip.findall("video"):
                    self.assertEqual(child.get("offset"), clip.get("start"))
                    self.assertEqual(value(child.get("duration")), duration)
                    watermarks += child.tag == "video"

            self.assertEqual(value(sequence.get("duration")), position)

        self.assertGreater(watermarks, 0)

    def test_5_clip_across_file_boundary_is_split_in_project(self):
        root = ET.parse(self.dir / "res" / "tiktoks.fcpxml").getroot()
        names = {}

        for project in root.iter("project"):
            spine = project.find("sequence").find("spine")
            names[project.get("name")] = len(list(spine))

        # candidate_002: 16..24 с пересекает границу на 20-й секунде
        self.assertEqual(names["TT 02 candidate_002"], 2)
        self.assertEqual(names["TT 01 candidate_001"], 1)

    def test_6_single_video_modes(self):
        """Режимы без отдельных файлов: нарезка из одного готового видео."""

        helpers.make_video(self.dir / "whole.mp4", 20, "640x360", 30, 440)

        horizontal = run(
            helpers.SCRIPTS / "render_clips.py", "horizontal",
            "--video", self.dir / "whole.mp4", "--candidates", self.dir / "cands.json",
            "--out-dir", self.dir / "sh", "--cut-output", self.dir / "single_cut.mp4",
        )
        self.assertEqual(horizontal.returncode, 0, horizontal.stdout + horizontal.stderr)

        for layout, extra in (("fit", []), ("split", ["--cam-box", "320:180:320:180"])):
            result = run(
                helpers.SCRIPTS / "render_clips.py", "vertical",
                "--video", self.dir / "whole.mp4", "--candidates", self.dir / "cands.json",
                "--out-dir", self.dir / f"v_{layout}", "--srt-dir", self.dir / f"v_{layout}",
                "--transcript", self.dir / "tr.json", "--layout", layout, *extra,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            video = self.dir / f"v_{layout}" / "candidate_001.mp4"
            self.assertEqual(probe(video, "stream=width,height").splitlines()[0], "1080,1920")

    def test_7_audio_is_normalized_for_tiktok(self):
        loudness = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", str(self.dir / "v" / "candidate_001.mp4"),
             "-af", "ebur128", "-f", "null", "-"],
            capture_output=True, text=True,
        ).stderr
        lufs = [float(line.split("I:")[1].split("LUFS")[0])
                for line in loudness.splitlines() if line.strip().startswith("I:")][-1]
        self.assertAlmostEqual(lufs, -14.0, delta=1.5)


if __name__ == "__main__":
    unittest.main()
