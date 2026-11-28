import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers

app = helpers.load_script("highlight_app.pyw", "highlight_app")


def make_project(tmp):
    scripts = Path(tmp) / "scripts"
    scripts.mkdir()
    (scripts / "run_pipeline_parts.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    return Path(tmp)


def make_job(tmp, **extra):
    game = Path(tmp) / "game 4.mkv"
    cam = Path(tmp) / "webc 4.mkv"
    game.write_bytes(b"x")
    cam.write_bytes(b"x")

    job = dict(app.DEFAULT_JOB)
    job.update(name="stream 4", game=[str(game)], cam=[str(cam)])
    job.update(extra)
    return job


class NamesAndPaths(unittest.TestCase):
    def test_sanitize_name(self):
        self.assertEqual(app.sanitize_name("stream 4 / best!"), "stream_4_best")
        self.assertEqual(app.sanitize_name("   "), "run")
        self.assertEqual(app.sanitize_name("Стрим 5"), "Стрим_5")

    def test_inside_project_becomes_relative(self):
        with tempfile.TemporaryDirectory() as tmp:
            inner = Path(tmp) / "rec" / "game 1.mkv"
            self.assertEqual(app.to_bash_path(inner, tmp), "rec/game 1.mkv")

    def test_outside_project_stays_absolute_with_forward_slashes(self):
        self.assertEqual(app.to_bash_path("D:\\other\\game.mkv", "/proj"), "D:/other/game.mkv")


class ValidationTests(unittest.TestCase):
    def test_valid_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            self.assertEqual(app.validate_job(make_job(tmp), project), [])

    def test_missing_files_and_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            job = make_job(tmp, name="", game=[], cam=["nope.mkv"])
            errors = app.validate_job(job, project)
            self.assertGreaterEqual(len(errors), 3)

    def test_zone_heights_must_sum_to_1920_and_be_even(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            self.assertTrue(app.validate_job(make_job(tmp, top_h=1000, cam_h=900), project))
            self.assertTrue(app.validate_job(make_job(tmp, top_h=1265, cam_h=655), project))
            self.assertEqual(app.validate_job(make_job(tmp, top_h=1264, cam_h=656), project), [])

    def test_tiktok_min_not_above_max(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            self.assertTrue(app.validate_job(make_job(tmp, tiktok_min=9, tiktok_max=6), project))

    def test_pipeline_script_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = make_job(tmp)
            self.assertTrue(any("run_pipeline_parts.sh" in e for e in app.validate_job(job, tmp)))


class EnvTests(unittest.TestCase):
    def test_env_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            job = make_job(tmp, tiktok_min=6, tiktok_max=9, mode=app.MODE_PROJECT, watermark="@chan")
            env = app.job_env(job, project, {"venv_activate": ""})

        self.assertEqual(env["GAMEPLAY_PARTS"], "game 4.mkv")
        self.assertEqual(env["WEBCAM_PARTS"], "webc 4.mkv")
        self.assertEqual(env["RUN_NAME"], "stream_4")
        self.assertEqual(env["PROJECT_ONLY"], "1")
        self.assertEqual(env["TIKTOK_COUNT"], "8")  # середина диапазона 6..9, вверх
        self.assertEqual(env["WATERMARK_TEXT"], "@chan")
        self.assertNotIn("WHISPERX_VENV_ACTIVATE", env)

    def test_render_mode_and_multiple_parts_use_pipe_separator(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(tmp)
            job = make_job(tmp, mode=app.MODE_RENDER)
            extra = Path(tmp) / "game 5.mkv"
            extra.write_bytes(b"x")
            job["game"].append(str(extra))
            env = app.job_env(job, project, {"venv_activate": "/v/activate"})

        self.assertEqual(env["PROJECT_ONLY"], "0")
        self.assertEqual(env["GAMEPLAY_PARTS"], "game 4.mkv|game 5.mkv")
        self.assertEqual(env["WHISPERX_VENV_ACTIVATE"], "/v/activate")


class LocalEnvTests(unittest.TestCase):
    def test_read_local_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "config.local.env").write_text(
                '# comment\nWATERMARK_TEXT="${WATERMARK_TEXT-@chan}"\nA=1\n', encoding="utf-8")
            values = app.read_local_env(tmp)

        self.assertEqual(values["WATERMARK_TEXT"], "@chan")
        self.assertEqual(values["A"], "1")

    def test_missing_file_is_empty(self):
        self.assertEqual(app.read_local_env("/nonexistent"), {})


class OutputParsingTests(unittest.TestCase):
    def test_carriage_return_lines_are_split(self):
        class Stream:
            def __init__(self, data):
                self.data = [data, b""]

            def read1(self, _):
                return self.data.pop(0)

        lines = list(app.iter_output_lines(Stream(b"a\rb\nc\r\nd")))
        self.assertEqual(lines, ["a", "b", "c", "d"])

    def test_stage_regex(self):
        match = app.STAGE_RE.search("[10:00:00] НАЧАЛО: ЭТАП 3/11 — РАСШИФРОВКА")
        self.assertEqual(match.groups(), ("3", "11"))


class SettingsTests(unittest.TestCase):
    def test_roundtrip_in_temp_appdata(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                "os.environ", {"APPDATA": tmp}):
            settings = app.default_settings()
            settings["queue"] = [{"name": "x"}]
            app.save_settings(settings)

            loaded = app.load_settings()
            self.assertEqual(loaded["queue"], [{"name": "x"}])
            self.assertTrue((Path(tmp) / "HighlightsStudio" / "settings.json").exists())

    def test_corrupt_settings_fall_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                "os.environ", {"APPDATA": tmp}):
            path = Path(tmp) / "HighlightsStudio" / "settings.json"
            path.parent.mkdir()
            path.write_text("{ not json", encoding="utf-8")
            self.assertEqual(app.load_settings()["queue"], [])


if __name__ == "__main__":
    unittest.main()
