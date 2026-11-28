import unittest

import helpers  # noqa: F401  (добавляет scripts в sys.path)
import subtitles

SEGMENTS = [{
    "words": [
        {"word": "привет", "start": 11.0, "end": 11.5},
        {"word": "мир.", "start": 11.6, "end": 12.0},
        {"word": "ну", "start": 141.0, "end": 141.3},
        {"word": "вот", "start": 141.4, "end": 141.8},
        {"word": "без_времени"},
    ]
}]


class TimestampTests(unittest.TestCase):
    def test_format(self):
        self.assertEqual(subtitles.timestamp(0), "00:00:00,000")
        self.assertEqual(subtitles.timestamp(3725.5), "01:02:05,500")

    def test_rounding(self):
        self.assertEqual(subtitles.timestamp(1.9996), "00:00:02,000")


class GroupingTests(unittest.TestCase):
    def words(self, count, pause=0.1):
        return [
            {"word": f"w{i}", "start": i * (0.2 + pause), "end": i * (0.2 + pause) + 0.2}
            for i in range(count)
        ]

    def test_max_five_words(self):
        groups = subtitles.make_groups(self.words(12))
        self.assertTrue(all(len(g) <= subtitles.MAX_WORDS for g in groups))
        self.assertEqual(sum(len(g) for g in groups), 12)

    def test_long_pause_splits(self):
        words = [
            {"word": "a", "start": 0.0, "end": 0.2},
            {"word": "b", "start": 3.0, "end": 3.2},
        ]
        self.assertEqual(len(subtitles.make_groups(words)), 2)

    def test_sentence_end_splits(self):
        words = [
            {"word": "Да.", "start": 0.0, "end": 0.2},
            {"word": "Нет", "start": 0.3, "end": 0.5},
        ]
        self.assertEqual(len(subtitles.make_groups(words)), 2)

    def test_empty_tokens_ignored(self):
        self.assertEqual(subtitles.make_groups([{"word": " ", "start": 0, "end": 1}]), [])

    def test_join_words_punctuation(self):
        self.assertEqual(subtitles.join_words(["Привет", ",", "мир", "!"]), "Привет, мир!")


class SrtTests(unittest.TestCase):
    def test_single_clip_times_are_relative(self):
        text, count = subtitles.make_srt({"start": 10, "end": 30}, SEGMENTS)
        self.assertEqual(count, 1)
        self.assertIn("00:00:01,000 --> 00:00:02,000", text)
        self.assertIn("привет мир.", text)

    def test_words_outside_window_are_skipped(self):
        text, count = subtitles.make_srt({"start": 200, "end": 210}, SEGMENTS)
        self.assertEqual((text, count), ("", 0))

    def test_word_cut_by_window_edge(self):
        text, _ = subtitles.make_srt({"start": 11.25, "end": 30}, SEGMENTS)
        self.assertIn("00:00:00,000", text)

    def test_build_srt_offsets_by_durations(self):
        clips = [{"start": 10, "end": 30}, {"start": 140, "end": 160}]
        text, count = subtitles.build_srt(clips, SEGMENTS)
        self.assertEqual(count, 2)
        # второй клип начинается на 20-й секунде ролика
        self.assertIn("00:00:21,000", text)

    def test_build_srt_uses_real_durations(self):
        clips = [{"start": 10, "end": 30}, {"start": 140, "end": 160}]
        text, _ = subtitles.build_srt(clips, SEGMENTS, durations=[20.5, 20.0])
        self.assertIn("00:00:21,500", text)


class LoadCandidatesTests(unittest.TestCase):
    def write(self, tmp, data):
        import json
        from pathlib import Path

        path = Path(tmp) / "c.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_ids_and_sorting(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"candidates": [
                {"id": 7, "start": 50, "end": 60},
                {"id": "candidate_002", "start": 10, "end": 20},
            ]})
            items = subtitles.load_candidates(path)

        self.assertEqual([i["_output_id"] for i in items], ["candidate_002", "candidate_007"])

    def test_bad_bounds_rejected(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"candidates": [{"id": 1, "start": 20, "end": 10}]})

            with self.assertRaises(ValueError):
                subtitles.load_candidates(path)

    def test_duplicate_ids_rejected(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, {"candidates": [
                {"id": 1, "start": 0, "end": 5},
                {"id": 1, "start": 10, "end": 15},
            ]})

            with self.assertRaises(ValueError):
                subtitles.load_candidates(path)


if __name__ == "__main__":
    unittest.main()
