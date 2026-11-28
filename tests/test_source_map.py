import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
import source_map


def fake_probe(durations):
    def probe(path):
        return {
            "path": Path(path), "duration": durations[str(path)],
            "has_video": True, "has_audio": True, "audio_streams": 1,
            "width": 1920, "height": 1080, "fps": Fraction(60),
            "audio_rate": 48000, "audio_channels": 2,
        }
    return probe


class PartMapTests(unittest.TestCase):
    def setUp(self):
        durations = {"a.mkv": 100.0, "b.mkv": 50.0}

        with mock.patch.object(source_map, "probe_media", fake_probe(durations)):
            self.map = source_map.PartMap(["a.mkv", "b.mkv"])
            self.shifted = source_map.PartMap(["a.mkv", "b.mkv"], offset=5.0)

    def test_total_and_boundaries(self):
        self.assertEqual(self.map.total, 150.0)
        self.assertEqual(self.map.boundaries(), [100.0])

    def test_at_first_and_second_part(self):
        index, info, local = self.map.at(30.0)
        self.assertEqual((index, str(info["path"]), local), (0, "a.mkv", 30.0))

        index, info, local = self.map.at(120.0)
        self.assertEqual((index, str(info["path"]), local), (1, "b.mkv", 20.0))

    def test_offset_shifts_boundary(self):
        # время файла = время стрима + 5, граница стрима на 95-й секунде
        self.assertEqual(self.shifted.boundaries(), [95.0])
        self.assertEqual(self.shifted.at(96.0)[0], 1)

    def test_last_part_catches_overflow(self):
        self.assertEqual(self.map.at(999.0)[0], 1)

    def test_split_interval_across_boundary(self):
        self.assertEqual(source_map.split_interval(90, 110, self.map), [(90, 100.0), (100.0, 110)])

    def test_split_interval_no_boundary(self):
        self.assertEqual(source_map.split_interval(10, 20, self.map), [(10, 20)])

    def test_split_uses_union_of_maps(self):
        durations = {"c.mkv": 60.0, "d.mkv": 90.0}

        with mock.patch.object(source_map, "probe_media", fake_probe(durations)):
            other = source_map.PartMap(["c.mkv", "d.mkv"])

        pieces = source_map.split_interval(50, 110, self.map, other)
        self.assertEqual([round(p[0]) for p in pieces], [50, 60, 100])

    def test_empty_parts_rejected(self):
        with self.assertRaises(ValueError):
            source_map.PartMap([])


if __name__ == "__main__":
    unittest.main()
